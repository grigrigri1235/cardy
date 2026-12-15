"""Windows console UI event wiring between table_screen and CardyClient (Issue #33)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
import time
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
_PASS_COMMAND = "pass"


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
        hand_card_ids = extract_hand_card_ids(self._current_state)
        hand_labels = extract_hand_labels(self._current_state)

        while True:
            if hand_card_ids:
                prompt = (
                    f"Select a card to play (1-{len(hand_card_ids)}, label or card_id), "
                    "'pass', or 'q' to quit: "
                )
            else:
                prompt = "No cards in hand (enter 'pass' or 'q' to quit): "

            try:
                raw_choice = self._input_fn(prompt)
            except KeyboardInterrupt:
                self._output_fn("\nExiting table session.")
                return GameSessionUIResult(
                    last_state=self._current_state,
                    quit_requested=True,
                )
            except EOFError:
                eof_outcome, state_updated = self._consume_drained_messages(
                    self._drain_queued_messages(allow_receive_fallback=False)
                )
                if eof_outcome is not None:
                    return eof_outcome
                if state_updated and _is_finished_phase(self._current_state):
                    return self._handle_finished_state()
                self._output_fn("\nExiting table session.")
                return GameSessionUIResult(
                    last_state=self._current_state,
                    quit_requested=True,
                )

            if not isinstance(raw_choice, str):
                raw_choice = str(raw_choice)
            cleaned = raw_choice.strip()

            pre_send_outcome, state_updated = self._consume_drained_messages(
                self._drain_queued_messages(allow_receive_fallback=False)
            )
            if pre_send_outcome is not None:
                return pre_send_outcome
            if state_updated and _is_finished_phase(self._current_state):
                return self._handle_finished_state()

            if cleaned.lower() in _QUIT_COMMANDS:
                self._output_fn("Exiting table session.")
                return GameSessionUIResult(
                    last_state=self._current_state,
                    quit_requested=True,
                )

            if state_updated:
                return None

            is_pass = cleaned.lower() == _PASS_COMMAND
            selected_card_id = (
                None if is_pass else resolve_card_selection(raw_choice, hand_card_ids, hand_labels)
            )
            if not is_pass and selected_card_id is None:
                if is_ambiguous_card_label(cleaned, hand_labels):
                    self._output_fn(
                        f"Card label {cleaned!r} is ambiguous (more than one "
                        "card in your hand has it). Use the card number "
                        "or card_id instead."
                    )
                elif hand_card_ids:
                    self._output_fn(
                        f"Invalid card selection {cleaned!r}. "
                        f"Enter 1-{len(hand_card_ids)}, a card label, a valid card_id, 'pass', "
                        "or 'q' to quit."
                    )
                else:
                    self._output_fn(
                        "Invalid selection — no playable cards in hand. "
                        "Enter 'pass' or 'q' to quit."
                    )
                continue

            try:
                if selected_card_id is None:
                    self._client.send_pass()
                else:
                    self._client.send_play([selected_card_id])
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
                self._output_fn(f"Failed to send card selection: {exc}")
                continue

            return self._await_post_play_response()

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
