"""Windows console UI event wiring between table_screen and CardyClient (Issue #33)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
import time
import unicodedata
from typing import Any

from cardy.networking.client import CardyClient, ClientError, ConnectionClosedError
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.table_screen import (
    extract_hand_card_ids,
    extract_hand_labels,
    is_ambiguous_card_label,
    format_error_notice,
    format_game_over_notice,
    is_local_players_turn,
    render_table_screen,
    resolve_card_selection,
)

InputFn = Callable[[str], str]
OutputFn = Callable[[str], Any]

_QUIT_COMMANDS = frozenset({"q", "quit"})
_TRUE_WORDS = frozenset({"y", "yes", "true"})
_FALSE_WORDS = frozenset({"n", "no", "false"})


def _validate_receive_timeout(receive_timeout: Any) -> float:
    if (
        isinstance(receive_timeout, bool)
        or not isinstance(receive_timeout, (int, float))
        or not math.isfinite(receive_timeout)
        or receive_timeout <= 0.0
    ):
        raise ValueError(
            f"receive_timeout must be a positive finite number, got {receive_timeout!r}."
        )
    return float(receive_timeout)


def _is_finished_phase(state_payload: Mapping[str, Any] | None) -> bool:
    if not isinstance(state_payload, Mapping):
        return False
    phase = state_payload.get("phase")
    return isinstance(phase, str) and phase.strip().upper() == "FINISHED"


def _synthesize_game_over_from_state(state_payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_winner_id = state_payload.get("winner_id")
    winner_id = (
        raw_winner_id
        if isinstance(raw_winner_id, str) and raw_winner_id
        else None
    )

    winner_username: str | None = None
    if winner_id is not None:
        raw_players = state_payload.get("players")
        if isinstance(raw_players, Sequence) and not isinstance(
            raw_players, (str, bytes, bytearray)
        ):
            for player in raw_players:
                if isinstance(player, Mapping) and player.get("player_id") == winner_id:
                    raw_name = player.get("username")
                    if isinstance(raw_name, str) and raw_name.strip():
                        winner_username = raw_name.strip()
                        break

    raw_reason = state_payload.get("reason")
    reason = (
        raw_reason.strip()
        if isinstance(raw_reason, str) and raw_reason.strip()
        else "finished"
    )

    return {
        "phase": "FINISHED",
        "reason": reason,
        "winner_id": winner_id,
        "winner_username": winner_username,
    }


def _clean(value: Any) -> str:
    """Server text as one line without control or text-reordering characters."""
    return "".join(
        " " if char in "\t\n\r" else char
        for char in str(value)
        if char in "\t\n\r"
        or unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
    ).strip()


class _Interrupted(Exception):
    """Input no longer applies: the session ends, or the table is redrawn."""

    def __init__(self, result: GameSessionUIResult | None = None) -> None:
        super().__init__()
        self.result = result


def _pending_choice(state: Mapping[str, Any]) -> Mapping[str, Any] | None:
    choice = state.get("pending_choice")
    return choice if isinstance(choice, Mapping) else None


def _available_actions(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    you = state.get("you")
    actions = you.get("available_actions") if isinstance(you, Mapping) else None
    if not isinstance(actions, Sequence):
        return []
    return [
        a for a in actions if isinstance(a, Mapping) and isinstance(a.get("action_type"), str)
    ]


def _card_count(action: Mapping[str, Any], key: str) -> int:
    """``min_cards`` or ``max_cards``; ``0`` when it is null."""
    value = action.get(key)
    return value if isinstance(value, int) else 0


def _match_action(
    text: str, actions: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any] | None, str]:
    """Split *text* into a listed action (by type or label) and the rest."""
    wanted = text.casefold()
    names = [
        (_clean(action[key]).casefold(), action)
        for key in ("action_type", "label")
        for action in actions
        if isinstance(action.get(key), str) and action[key]
    ]
    for name, action in names:
        if wanted == name:
            return action, ""
    # Longest name first, since one name may start another.
    for name, action in sorted(names, key=lambda item: -len(item[0])):
        if wanted.startswith(f"{name} "):
            return action, text[len(name) :].strip()
    return None, ""


def _match_cards(
    text: str, card_ids: Sequence[str], labels: Sequence[str]
) -> list[str] | None:
    """Card ids for one card, or several split by commas; ``None`` if any is wrong."""
    single = resolve_card_selection(text, card_ids, labels)
    if single is not None:
        return [single]
    chosen = [resolve_card_selection(part, card_ids, labels) for part in text.split(",")]
    if None in chosen or len(set(chosen)) != len(chosen):
        return None
    return chosen


def _match_option(text: str, options: Sequence[Mapping[str, Any]]) -> str | None:
    """The value of the option named by number, value or label."""
    if text.isascii() and text.isdigit() and 1 <= int(text) <= len(options):
        return options[int(text) - 1].get("value")
    for key in ("value", "label"):
        matches = [
            o for o in options if _clean(o.get(key, "")).casefold() == text.casefold()
        ]
        if len(matches) == 1:
            return matches[0].get("value")
    return None


def _parse_parameter(text: str, schema: Mapping[str, Any]) -> Any:
    """The typed value of a parameter, or ``None`` if *text* does not fit."""
    kind = schema.get("type")
    if kind == "integer":
        try:
            number = int(text)
        except ValueError:
            return None
        low, high = schema.get("min"), schema.get("max")
        if (low is not None and number < low) or (high is not None and number > high):
            return None
        return number
    if kind == "boolean":
        word = text.casefold()
        if word in _TRUE_WORDS:
            return True
        return False if word in _FALSE_WORDS else None
    if kind == "option":
        return _match_option(text, schema.get("options") or [])
    return text or None


@dataclass(slots=True)
class GameSessionUIResult:
    """Outcome returned when the interactive console table session ends."""

    game_over: dict[str, Any] | None = None
    last_state: dict[str, Any] | None = None
    disconnected: bool = False
    quit_requested: bool = False


class TableEventController:
    """Coordinates console table UI rendering/input with ``CardyClient`` network events."""

    def __init__(
        self,
        client: CardyClient,
        *,
        input_fn: InputFn = input,
        output_fn: OutputFn = print,
        initial_state: Mapping[str, Any] | None = None,
        initial_game_over: Mapping[str, Any] | None = None,
        receive_timeout: float = 0.5,
    ) -> None:
        if client is None:
            raise ValueError("client must not be None.")
        if not callable(input_fn):
            raise TypeError("input_fn must be callable.")
        if not callable(output_fn):
            raise TypeError("output_fn must be callable.")
        if initial_state is not None and not isinstance(initial_state, Mapping):
            raise TypeError("initial_state must be a mapping or None.")
        if initial_game_over is not None and not isinstance(initial_game_over, Mapping):
            raise TypeError("initial_game_over must be a mapping or None.")

        self._client = client
        self._input_fn = input_fn
        self._output_fn = output_fn
        self._receive_timeout = _validate_receive_timeout(receive_timeout)
        self._current_state: dict[str, Any] | None = (
            dict(initial_state) if initial_state is not None else None
        )
        self._initial_game_over: dict[str, Any] | None = (
            dict(initial_game_over) if initial_game_over is not None else None
        )

    @property
    def client(self) -> CardyClient:
        """Return the bound ``CardyClient`` instance."""
        return self._client

    @property
    def current_state(self) -> dict[str, Any] | None:
        """Return the latest ``STATE_UPDATE`` payload, if available."""
        return dict(self._current_state) if self._current_state is not None else None

    def run(self) -> GameSessionUIResult:
        """Execute the table event loop until ``GAME_OVER``, quit, or disconnect."""
        if self._initial_game_over is not None:
            return self._emit_game_over(self._initial_game_over)

        if self._current_state is None:
            early_result = self._await_initial_state()
            if early_result is not None:
                return early_result

        while True:
            assert self._current_state is not None

            if _is_finished_phase(self._current_state):
                return self._handle_finished_state()

            if is_local_players_turn(
                self._current_state, local_player_id=self._client.player_id
            ):
                turn_result = self._handle_local_turn()
            else:
                turn_result = self._handle_out_of_turn()

            if turn_result is not None:
                return turn_result

    def _emit_game_over(
        self,
        payload: Mapping[str, Any],
        *,
        disconnected: bool = False,
    ) -> GameSessionUIResult:
        game_over_dict = dict(payload)
        notice = format_game_over_notice(
            game_over_dict, local_player_id=self._client.player_id
        )
        self._output_fn(notice)
        return GameSessionUIResult(
            game_over=game_over_dict,
            last_state=self._current_state,
            disconnected=disconnected,
        )

    def _await_initial_state(self) -> GameSessionUIResult | None:
        self._output_fn("Waiting for game state from server...")
        while self._current_state is None:
            msg = self._client.receive(timeout=self._receive_timeout)
            if msg is None:
                if not self._client.is_connected:
                    self._output_fn("Disconnected from server.")
                    return GameSessionUIResult(
                        last_state=self._current_state,
                        disconnected=True,
                    )
                continue

            outcome = self._process_non_state_or_state_message(msg)
            if outcome is not None:
                return outcome
        return None

    def _handle_out_of_turn(self) -> GameSessionUIResult | None:
        assert self._current_state is not None
        render_table_screen(
            self._current_state,
            local_player_id=self._client.player_id,
            output_fn=self._output_fn,
        )
        self._output_fn(
            "Not your turn — card selection is disabled. Waiting for active player..."
        )

        while True:
            msg = self._client.receive(timeout=self._receive_timeout)
            if msg is None:
                if not self._client.is_connected:
                    self._output_fn("Disconnected from server.")
                    return GameSessionUIResult(
                        last_state=self._current_state,
                        disconnected=True,
                    )
                continue

            if msg.type is MessageType.GAME_OVER:
                return self._emit_game_over(msg.payload)

            if msg.type is MessageType.ERROR:
                self._output_fn(format_error_notice(msg.payload))
                continue

            if msg.type is MessageType.STATE_UPDATE:
                self._current_state = dict(msg.payload)
                return None

    def _handle_local_turn(self) -> GameSessionUIResult | None:
        assert self._current_state is not None
        render_table_screen(
            self._current_state,
            local_player_id=self._client.player_id,
            output_fn=self._output_fn,
        )
        try:
            while True:
                choice = _pending_choice(self._current_state)
                if choice is not None:
                    action_type, payload = "choose", self._ask_choice(choice)
                else:
                    move = self._ask_move()
                    if move is None:
                        continue
                    action_type, payload = move

                try:
                    self._client.send_action(action_type, payload)
                except ConnectionClosedError:
                    closed_outcome, state_updated = self._consume_drained_messages(
                        self._drain_queued_messages(allow_receive_fallback=True)
                    )
                    if closed_outcome is not None:
                        return closed_outcome
                    if state_updated and _is_finished_phase(self._current_state):
                        return self._handle_finished_state()
                    self._output_fn("Disconnected from server.")
                    return GameSessionUIResult(
                        last_state=self._current_state,
                        disconnected=True,
                    )
                except ClientError as exc:
                    err_outcome, state_updated = self._consume_drained_messages(
                        self._drain_queued_messages(allow_receive_fallback=False)
                    )
                    if err_outcome is not None:
                        return err_outcome
                    if state_updated:
                        if _is_finished_phase(self._current_state):
                            return self._handle_finished_state()
                        return None
                    self._output_fn(f"Failed to send card selection: {_clean(exc)}")
                    continue

                return self._await_post_play_response()
        except _Interrupted as stop:
            return stop.result

    def _ask(self, prompt: str) -> str:
        """Read one answer; raise ``_Interrupted`` if it must not be acted on."""
        quit_result = GameSessionUIResult(
            last_state=self._current_state, quit_requested=True
        )
        try:
            raw = self._input_fn(prompt)
        except KeyboardInterrupt:
            self._output_fn("\nExiting table session.")
            raise _Interrupted(quit_result) from None
        except EOFError:
            outcome, state_updated = self._consume_drained_messages(
                self._drain_queued_messages(allow_receive_fallback=False)
            )
            if outcome is not None:
                raise _Interrupted(outcome) from None
            if state_updated and _is_finished_phase(self._current_state):
                raise _Interrupted(self._handle_finished_state()) from None
            self._output_fn("\nExiting table session.")
            quit_result.last_state = self._current_state
            raise _Interrupted(quit_result) from None

        cleaned = str(raw).strip()
        outcome, state_updated = self._consume_drained_messages(
            self._drain_queued_messages(allow_receive_fallback=False)
        )
        if outcome is not None:
            raise _Interrupted(outcome)
        if state_updated and _is_finished_phase(self._current_state):
            raise _Interrupted(self._handle_finished_state())
        if cleaned.lower() in _QUIT_COMMANDS:
            self._output_fn("Exiting table session.")
            quit_result.last_state = self._current_state
            raise _Interrupted(quit_result)
        if state_updated:
            # The answer was typed for an old table: drop it and redraw.
            raise _Interrupted()
        return cleaned

    def _ask_choice(self, choice: Mapping[str, Any]) -> dict[str, Any]:
        options = list(choice.get("options") or [])
        prompt = f"Choose (1-{len(options)}, value or label), or 'q' to quit: "
        while True:
            answer = self._ask(prompt)
            value = _match_option(answer, options)
            if value is not None:
                return {"choice_id": choice.get("choice_id"), "value": value}
            self._output_fn(f"Invalid choice {answer!r}. Enter an option or 'q' to quit.")

    def _ask_move(self) -> tuple[str, dict[str, Any]] | None:
        """Read one command; ``None`` after a hint, when nothing is to be sent."""
        assert self._current_state is not None
        actions = _available_actions(self._current_state)
        card_ids = extract_hand_card_ids(self._current_state)
        labels = extract_hand_labels(self._current_state)
        card_actions = [a for a in actions if a.get("kind") == "card_selection"]
        names = "".join(f"{a['action_type']!r}, " for a in actions)

        if card_ids and card_actions:
            prompt = (
                f"Select a card to play (1-{len(card_ids)}, label or card_id), "
                f"{names}or 'q' to quit: "
            )
        elif not card_ids:
            prompt = f"No cards in hand (enter {names}or 'q' to quit): "
        else:
            prompt = f"Enter {names}or 'q' to quit: "
        text = self._ask(prompt)

        cards = _match_cards(text, card_ids, labels)
        if cards is not None and card_actions:
            action = next(
                (
                    a
                    for a in card_actions
                    if _card_count(a, "min_cards")
                    <= len(cards)
                    <= _card_count(a, "max_cards")
                    and set(cards) <= set(a.get("playable_card_ids", ()))
                ),
                card_actions[0],
            )
        else:
            action, rest = _match_action(text, actions)
            if action is None:
                self._hint(text, text.split(","), labels, names)
                return None
            cards = []
            if not rest and action in card_actions and _card_count(action, "min_cards"):
                rest = self._ask(f"Cards for {_clean(action.get('label'))} (or 'q' to quit): ")
                if not rest:
                    self._hint(rest, [], labels, names)
                    return None
            if rest:
                cards = _match_cards(rest, card_ids, labels)
                if cards is None or action not in card_actions:
                    self._hint(rest, rest.split(","), labels, names)
                    return None

        payload: dict[str, Any] = {"card_ids": cards} if cards else {}
        payload.update(self._ask_parameters(action))
        return action["action_type"], payload

    def _hint(
        self, text: str, parts: Sequence[str], labels: Sequence[str], names: str
    ) -> None:
        for part in parts:
            if is_ambiguous_card_label(part, labels):
                self._output_fn(
                    f"Card label {part.strip()!r} is ambiguous (more than one "
                    "card in your hand has it). Use the card number "
                    "or card_id instead."
                )
                return
        self._output_fn(
            f"Invalid card selection {text!r}. Enter cards (number, label or card_id, "
            f"split by commas), {names}or 'q' to quit."
        )

    def _ask_parameters(self, action: Mapping[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for name, schema in (action.get("params_schema") or {}).items():
            if not schema.get("required", True):
                continue
            label = _clean(schema.get("label") or name)
            options = schema.get("options") or []
            if schema.get("type") == "option":
                for number, option in enumerate(options, start=1):
                    self._output_fn(f"  {number}. {_clean(option.get('label'))}")
            hint = " (y/n)" if schema.get("type") == "boolean" else ""
            while True:
                answer = self._ask(f"{label}{hint}: ")
                value = _parse_parameter(answer, schema)
                if value is not None:
                    values[name] = value
                    break
                self._output_fn(f"Invalid value {answer!r} for {label}.")
        return values

    def _await_post_play_response(self) -> GameSessionUIResult | None:
        while True:
            msg = self._client.receive(timeout=self._receive_timeout)
            if msg is None:
                if not self._client.is_connected:
                    self._output_fn("Disconnected from server.")
                    return GameSessionUIResult(
                        last_state=self._current_state,
                        disconnected=True,
                    )
                continue

            outcome = self._process_non_state_or_state_message(msg)
            if outcome is not None:
                return outcome
            if msg.type in (MessageType.STATE_UPDATE, MessageType.ERROR):
                return None

    def _handle_finished_state(self) -> GameSessionUIResult:
        assert self._current_state is not None
        render_table_screen(
            self._current_state,
            local_player_id=self._client.player_id,
            output_fn=self._output_fn,
        )

        deadline = time.monotonic() + self._receive_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break

            msg = self._client.receive(timeout=remaining)
            if msg is None:
                if not self._client.is_connected:
                    break
                continue

            if msg.type is MessageType.GAME_OVER:
                return self._emit_game_over(msg.payload)
            if msg.type is MessageType.ERROR:
                self._output_fn(format_error_notice(msg.payload))
            elif msg.type is MessageType.STATE_UPDATE:
                self._current_state = dict(msg.payload)

        synthesized = _synthesize_game_over_from_state(self._current_state)
        return self._emit_game_over(
            synthesized,
            disconnected=not self._client.is_connected,
        )

    def _drain_queued_messages(
        self, *, allow_receive_fallback: bool = False
    ) -> list[WireMessage]:
        poll_fn = getattr(self._client, "poll_messages", None)
        if callable(poll_fn):
            return list(poll_fn())
        if not allow_receive_fallback:
            return []
        messages: list[WireMessage] = []
        while True:
            msg = self._client.receive(timeout=0)
            if msg is None:
                break
            messages.append(msg)
        return messages

    def _consume_drained_messages(
        self, messages: Sequence[WireMessage]
    ) -> tuple[GameSessionUIResult | None, bool]:
        state_updated = False
        for msg in messages:
            if msg.type is MessageType.GAME_OVER:
                return self._emit_game_over(msg.payload), state_updated
            if msg.type is MessageType.ERROR:
                self._output_fn(format_error_notice(msg.payload))
            elif msg.type is MessageType.STATE_UPDATE:
                self._current_state = dict(msg.payload)
                state_updated = True
        return None, state_updated

    def _process_non_state_or_state_message(
        self, msg: WireMessage
    ) -> GameSessionUIResult | None:
        if msg.type is MessageType.GAME_OVER:
            return self._emit_game_over(msg.payload)
        if msg.type is MessageType.ERROR:
            self._output_fn(format_error_notice(msg.payload))
            return None
        if msg.type is MessageType.STATE_UPDATE:
            self._current_state = dict(msg.payload)
            return None
        return None


def run_table_session(
    client: CardyClient,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
    initial_state: Mapping[str, Any] | None = None,
    initial_game_over: Mapping[str, Any] | None = None,
    receive_timeout: float = 0.5,
) -> GameSessionUIResult:
    """Run the interactive Windows console table session wired to *client*."""
    controller = TableEventController(
        client,
        input_fn=input_fn,
        output_fn=output_fn,
        initial_state=initial_state,
        initial_game_over=initial_game_over,
        receive_timeout=receive_timeout,
    )
    return controller.run()


__all__ = [
    "GameSessionUIResult",
    "InputFn",
    "OutputFn",
    "TableEventController",
    "run_table_session",
]
