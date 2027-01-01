"""Unit and TCP end-to-end tests for UI event wiring (Issue #33)."""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Sequence
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.networking.client import CardyClient, ClientError, ConnectionClosedError
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ServerConfig
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.events import (
    GameSessionUIResult,
    TableEventController,
    run_table_session,
)
from tests.doubles.fake_engine import FakeGameEngine


class _FakeTableClient:
    """Minimal in-memory client double matching the CardyClient surface used by events.py."""

    def __init__(
        self,
        player_id: str = "player-1",
        incoming: list[WireMessage | None] | None = None,
        *,
        connected: bool = True,
        send_error: Exception | None = None,
    ) -> None:
        self.player_id = player_id
        self.is_connected = connected
        self._incoming: deque[WireMessage | None] = deque(incoming or [])
        self.sent_cards: list[str] = []
        self.pass_count = 0
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self._send_error = send_error

    def receive(self, timeout: float | None = None) -> WireMessage | None:  # noqa: ARG002
        if not self._incoming:
            self.is_connected = False
            return None
        item = self._incoming.popleft()
        if item is None and not self._incoming:
            # Allow tests to mark disconnect via None when connected=False,
            # or simulate transient timeout when connected=True and more items follow.
            pass
        return item

    def send_action(self, action_type: str, payload: Any = None) -> None:
        if self._send_error is not None:
            raise self._send_error
        self.sent.append((action_type, dict(payload or {})))
        if action_type == "play":
            self.sent_cards.extend(payload["card_ids"])
        elif action_type == "pass":
            self.pass_count += 1


class _ScriptedTimeoutClient(_FakeTableClient):
    """Fake client where explicit (item, next_connected) pairs control timeout vs EOF."""

    def __init__(
        self,
        player_id: str = "player-1",
        steps: list[tuple[WireMessage | None, bool]] | None = None,
    ) -> None:
        super().__init__(player_id=player_id, connected=True)
        self._steps: deque[tuple[WireMessage | None, bool]] = deque(steps or [])

    def receive(self, timeout: float | None = None) -> WireMessage | None:  # noqa: ARG002
        if not self._steps:
            self.is_connected = False
            return None
        item, next_connected = self._steps.popleft()
        self.is_connected = next_connected
        return item


def _action(
    action_type: str,
    label: str,
    cards: list[str] | None = None,
    min_cards: int = 0,
    max_cards: int = 0,
    params: dict[str, Any] | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    kind = kind or ("card_selection" if max_cards else "simple")
    takes_cards = kind == "card_selection"
    return {
        "action_type": action_type,
        "kind": kind,
        "label": label,
        "style": "primary" if takes_cards else "secondary",
        "playable_card_ids": list(cards or []),
        "min_cards": min_cards if takes_cards else None,
        "max_cards": max_cards if takes_cards else None,
        "params_schema": params,
        "choice_id": None,
        "options": [],
    }


def _play_and_pass(hand: list[str]) -> list[dict[str, Any]]:
    play = [_action("play", "Play", hand, 1, len(hand))] if hand else []
    return [*play, _action("pass", "Pass")]


def _make_state_payload(
    *,
    phase: str = "PLAYING",
    local_id: str = "player-1",
    local_name: str = "Alice",
    hand_ids: list[str] | None = None,
    active_player_id: str | None = "player-1",
    winner_id: str | None = None,
    top_card_id: str | None = None,
    table_count: int = 0,
    reason: str | None = None,
) -> dict[str, Any]:
    resolved_hand = ["a1", "a2"] if hand_ids is None else hand_ids
    payload: dict[str, Any] = {
        "phase": phase,
        "you": {
            "player_id": local_id,
            "username": local_name,
            "hand": [{"card_id": cid} for cid in resolved_hand],
            "available_actions": (
                _play_and_pass(resolved_hand) if active_player_id == local_id else []
            ),
        },
        "players": [
            {
                "player_id": "player-1",
                "username": "Alice",
                "card_count": len(resolved_hand) if local_id == "player-1" else 2,
                "is_active": active_player_id == "player-1",
            },
            {
                "player_id": "player-2",
                "username": "Bob",
                "card_count": len(resolved_hand) if local_id == "player-2" else 2,
                "is_active": active_player_id == "player-2",
            },
        ],
        "active_player_id": active_player_id,
        "winner_id": winner_id,
        "table": {
            "cards": [{"card_id": top_card_id}] if top_card_id is not None else [],
            "top_card": {"card_id": top_card_id} if top_card_id is not None else None,
            "count": table_count,
        },
        "zones": [
            {
                "zone_id": "table_pile",
                "label": "Table Pile",
                "layout": "stack",
                "count": table_count,
                "top_card": {"card_id": top_card_id} if top_card_id is not None else None,
                "cards": [],
            }
        ],
    }
    if reason is not None:
        payload["reason"] = reason
    return payload


def _make_scripted_io(
    responses: list[str | BaseException],
) -> tuple[Any, list[str], list[str]]:
    iterator = iter(responses)
    outputs: list[str] = []
    prompts: list[str] = []

    def _input(prompt: str = "") -> str:
        prompts.append(prompt)
        outputs.append(prompt)
        try:
            item = next(iterator)
        except StopIteration as exc:
            raise AssertionError(
                f"Unexpected extra prompt {prompt!r}; outputs={outputs!r}"
            ) from exc
        if isinstance(item, BaseException):
            raise item
        return item

    def _output(text: str = "") -> None:
        outputs.append(str(text))

    return _input, outputs, prompts


def _recv_until_type(
    client: CardyClient, msg_type: MessageType, timeout: float = 3.0
) -> WireMessage:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        msg = client.receive(timeout=remaining)
        if msg is None:
            if not client.is_connected:
                break
            continue
        if msg.type is msg_type:
            return msg
    raise AssertionError(f"Timed out waiting for {msg_type.value}.")


def _wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _active_cardy_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.is_alive()
        and (
            t.name.startswith("cardy-server-")
            or t.name.startswith("cardy-client-")
            or t.name.startswith("cardy-gameover-")
        )
    ]


def test_events_module_respects_r5_decoupling_and_windows_constraints() -> None:
    module_path = (
        Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "events.py"
    )
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported_modules: set[str] = set()
    imported_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_modules.add(node.module)
            for alias in node.names:
                imported_names.add(alias.name)

    forbidden_prefixes = ("tests", "tkinter", "pygame", "readline", "select")
    for mod in imported_modules:
        assert not any(
            mod == prefix or mod.startswith(f"{prefix}.")
            for prefix in forbidden_prefixes
        ), f"Forbidden module imported in events.py: {mod}"
    assert "FakeGameEngine" not in imported_names
    assert "FakeGame" not in source


def test_controller_argument_validation() -> None:
    client = _FakeTableClient()
    with pytest.raises(ValueError, match="client"):
        run_table_session(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="input_fn"):
        run_table_session(client, input_fn="not-callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="output_fn"):
        run_table_session(client, output_fn="not-callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="initial_state"):
        run_table_session(client, initial_state=["bad"])  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="initial_game_over"):
        run_table_session(client, initial_game_over="bad")  # type: ignore[arg-type]
    for bad_timeout in (0, -0.5, True, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="receive_timeout"):
            run_table_session(client, receive_timeout=bad_timeout)  # type: ignore[arg-type]


def test_initial_game_over_shortcut_renders_notice_and_returns() -> None:
    client = _FakeTableClient(player_id="player-1")
    outputs: list[str] = []

    def _forbidden_input(_prompt: str) -> str:
        raise AssertionError("input_fn must not be called when initial_game_over is set")

    game_over_payload = {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=_forbidden_input,
        output_fn=outputs.append,
        initial_game_over=game_over_payload,
    )

    assert isinstance(result, GameSessionUIResult)
    assert result.game_over == game_over_payload
    assert result.disconnected is False
    assert result.quit_requested is False
    assert client.sent_cards == []
    assert any("YOU WIN! (Alice (player-1))" in line for line in outputs)


def test_out_of_turn_disables_card_selection_and_waits_for_turn_or_game_over() -> None:
    opp_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-2",
        hand_ids=["a1", "a2"],
    )
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1", "a2"],
        top_card_id="b1",
        table_count=1,
    )
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    # Include a transient receive timeout (None with is_connected=True) while out of turn
    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[
            (None, True),
            (WireMessage(MessageType.STATE_UPDATE, own_turn), True),
            (WireMessage(MessageType.GAME_OVER, game_over), True),
        ],
    )

    prompts: list[str] = []
    outputs: list[str] = []

    def _input(prompt: str) -> str:
        prompts.append(prompt)
        # Must only be called AFTER own_turn has been rendered (never during out-of-turn)
        assert any("Not your turn" in line for line in outputs)
        assert any(">>> YOUR TURN <<<" in line for line in outputs)
        return "1"

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=_input,
        output_fn=outputs.append,
        initial_state=opp_turn,
        receive_timeout=0.05,
    )

    assert len(prompts) == 1
    assert client.sent_cards == ["a1"]
    assert result.game_over == game_over
    assert result.disconnected is False
    assert result.quit_requested is False
    # Out-of-turn screen rendered once (not duplicated across transient timeout)
    assert len([line for line in outputs if "Not your turn" in line]) == 1
    assert any("card selection is disabled" in line.lower() for line in outputs)
    assert any("YOU WIN!" in line for line in outputs)


def test_in_turn_selection_by_index_and_by_card_id_sends_play_card() -> None:
    turn1 = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["card-alpha", "card-beta"],
    )
    turn2 = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["card-beta"],
        top_card_id="card-alpha",
        table_count=1,
    )
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[
            (WireMessage(MessageType.STATE_UPDATE, turn1), True),
            (WireMessage(MessageType.STATE_UPDATE, turn2), True),
            (WireMessage(MessageType.GAME_OVER, game_over), True),
        ],
    )
    # First select by 1-based index ("1" -> "card-alpha"), then by exact card_id ("card-beta")
    input_fn, outputs, prompts = _make_scripted_io([" 1 ", " card-beta "])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=None,
        receive_timeout=0.05,
    )

    assert len(prompts) == 2
    assert client.sent_cards == ["card-alpha", "card-beta"]
    assert result.game_over == game_over
    assert result.last_state == turn2
    assert any("Waiting for game state from server" in line for line in outputs)
    assert any("GAME OVER" in line for line in outputs)


def test_invalid_local_card_choice_reprompts_without_network_send() -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1", "a2"],
    )
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[(WireMessage(MessageType.GAME_OVER, game_over), True)],
    )
    input_fn, outputs, prompts = _make_scripted_io(["", "0", "3", "bad-card", "2"])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )

    assert len(prompts) == 5
    assert client.sent_cards == ["a2"]
    assert len([line for line in outputs if "Invalid card selection" in line]) == 4
    assert result.game_over == game_over


def test_error_payload_displayed_cleanly_and_turn_recovered() -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1", "a2"],
    )
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[
            (
                WireMessage(
                    MessageType.ERROR,
                    {"code": "INVALID_CARD", "message": "Card 'a1' is blocked by rule."},
                ),
                True,
            ),
            (WireMessage(MessageType.GAME_OVER, game_over), True),
        ],
    )
    input_fn, outputs, prompts = _make_scripted_io(["1", "2"])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )

    assert len(prompts) == 2
    assert client.sent_cards == ["a1", "a2"]
    assert "[ERROR:INVALID_CARD] Card 'a1' is blocked by rule." in outputs
    assert result.game_over == game_over


def test_error_payload_received_while_out_of_turn_displays_and_continues() -> None:
    opp_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-2",
        hand_ids=["a1"],
    )
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-2",
        "winner_username": "Bob",
    }
    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[
            (
                WireMessage(
                    MessageType.ERROR,
                    {"code": "OUT_OF_TURN", "message": "Wait for Bob."},
                ),
                True,
            ),
            (WireMessage(MessageType.GAME_OVER, game_over), True),
        ],
    )

    outputs: list[str] = []
    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=lambda _p: (_ for _ in ()).throw(AssertionError("should not prompt")),
        output_fn=outputs.append,
        initial_state=opp_turn,
        receive_timeout=0.05,
    )

    assert "[ERROR:OUT_OF_TURN] Wait for Bob." in outputs
    assert any("Winner is Bob (player-2)." in line for line in outputs)
    assert result.game_over == game_over


@pytest.mark.parametrize("quit_input", ["q", "Q", "quit", "  QUIT  "])
def test_quit_command_exits_cleanly(quit_input: str) -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1"],
    )
    client = _FakeTableClient(player_id="player-1")
    input_fn, outputs, _prompts = _make_scripted_io([quit_input])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=own_turn,
    )

    assert result.quit_requested is True
    assert result.disconnected is False
    assert result.game_over is None
    assert result.last_state == own_turn
    assert client.sent_cards == []


@pytest.mark.parametrize("exc", [EOFError(), KeyboardInterrupt()])
def test_eof_and_keyboard_interrupt_exit_cleanly(exc: BaseException) -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1"],
    )
    client = _FakeTableClient(player_id="player-1")
    input_fn, outputs, _prompts = _make_scripted_io([exc])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=own_turn,
    )

    assert result.quit_requested is True
    assert result.disconnected is False
    assert result.game_over is None
    assert client.sent_cards == []
    assert any("Exiting table session" in line for line in outputs)


def test_disconnect_resilience_across_wait_and_send() -> None:
    # 1. Disconnect while waiting for initial state
    c_init = _ScriptedTimeoutClient(player_id="player-1", steps=[(None, False)])
    outputs_init: list[str] = []
    res_init = run_table_session(
        c_init,  # type: ignore[arg-type]
        output_fn=outputs_init.append,
        receive_timeout=0.05,
    )
    assert res_init.disconnected is True
    assert res_init.quit_requested is False
    assert res_init.game_over is None
    assert any("Disconnected from server" in line for line in outputs_init)

    # 2. Disconnect while waiting out of turn
    opp_turn = _make_state_payload(local_id="player-1", active_player_id="player-2")
    c_opp = _ScriptedTimeoutClient(player_id="player-1", steps=[(None, False)])
    outputs_opp: list[str] = []
    res_opp = run_table_session(
        c_opp,  # type: ignore[arg-type]
        output_fn=outputs_opp.append,
        initial_state=opp_turn,
        receive_timeout=0.05,
    )
    assert res_opp.disconnected is True
    assert res_opp.last_state == opp_turn

    # 3. ConnectionClosedError when sending a play
    own_turn = _make_state_payload(local_id="player-1", active_player_id="player-1")
    c_send_err = _FakeTableClient(
        player_id="player-1",
        send_error=ConnectionClosedError("socket closed"),
    )
    input_fn, outputs_send, _ = _make_scripted_io(["1"])
    res_send = run_table_session(
        c_send_err,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs_send.append,
        initial_state=own_turn,
    )
    assert res_send.disconnected is True
    assert res_send.last_state == own_turn

    # 4. Generic ClientError when sending a play allows recovery
    class _RecoveringClient(_FakeTableClient):
        def __init__(self) -> None:
            super().__init__(
                player_id="player-1",
                incoming=[
                    WireMessage(
                        MessageType.GAME_OVER,
                        {
                            "phase": "FINISHED",
                            "reason": "empty_hand",
                            "winner_id": "player-1",
                            "winner_username": "Alice",
                        },
                    )
                ],
            )
            self._attempts = 0

        def send_action(self, action_type: str, payload: Any = None) -> None:
            self._attempts += 1
            if self._attempts == 1:
                raise ClientError("transient send error", code="SEND_FAIL")
            super().send_action(action_type, payload)

    c_rec = _RecoveringClient()
    in_rec, out_rec, _ = _make_scripted_io(["1", "1"])
    res_rec = run_table_session(
        c_rec,  # type: ignore[arg-type]
        input_fn=in_rec,
        output_fn=out_rec.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_rec.game_over is not None
    assert any("Failed to send card selection" in line for line in out_rec)


def test_finished_phase_in_state_update_handles_game_over_or_synthesizes_notice() -> None:
    finished_state = _make_state_payload(
        phase="FINISHED",
        local_id="player-1",
        hand_ids=[],
        active_player_id=None,
        winner_id="player-2",
        reason="empty_hand",
    )

    # Case A: GAME_OVER follows STATE_UPDATE(phase="FINISHED")
    go_payload = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-2",
        "winner_username": "Bob",
    }
    c_with_go = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[(WireMessage(MessageType.GAME_OVER, go_payload), True)],
    )
    out_a: list[str] = []
    res_a = run_table_session(
        c_with_go,  # type: ignore[arg-type]
        input_fn=lambda _p: (_ for _ in ()).throw(AssertionError("must not prompt")),
        output_fn=out_a.append,
        initial_state=finished_state,
        receive_timeout=0.1,
    )
    assert res_a.game_over == go_payload
    assert any("Winner is Bob (player-2)." in line for line in out_a)

    # Case B: Connection closes right after STATE_UPDATE(phase="FINISHED") without GAME_OVER
    c_no_go = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[(None, False)],
    )
    out_b: list[str] = []
    res_b = run_table_session(
        c_no_go,  # type: ignore[arg-type]
        input_fn=lambda _p: (_ for _ in ()).throw(AssertionError("must not prompt")),
        output_fn=out_b.append,
        initial_state=finished_state,
        receive_timeout=0.1,
    )
    assert res_b.game_over == {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-2",
        "winner_username": "Bob",
    }
    assert res_b.disconnected is True
    assert any("Winner is Bob (player-2)." in line for line in out_b)


def test_real_tcp_two_client_end_to_end_table_session() -> None:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        game_name="ui-events-e2e",
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(config)
    engine = FakeGameEngine(
        config=config,
        hands={
            "player-1": ["alice-1", "alice-2"],
            "player-2": ["bob-1", "bob-2"],
        },
    )
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        shutdown_mode=ShutdownMode.CLOSE,
    )
    assert router.game_over_coordinator is not None

    server.start()
    try:
        with CardyClient() as c_alice, CardyClient() as c_bob:
            c_alice.connect(server.host, server.port, "Alice")
            c_bob.connect(server.host, server.port, "Bob")
            _recv_until_type(c_alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(c_bob, MessageType.LOBBY_UPDATE)
            c_alice.poll_messages()
            c_bob.poll_messages()

            c_alice.send_start_game()
            init_alice = _recv_until_type(c_alice, MessageType.STATE_UPDATE).payload
            init_bob = _recv_until_type(c_bob, MessageType.STATE_UPDATE).payload
            assert init_alice["active_player_id"] == "player-1"
            assert init_bob["active_player_id"] == "player-1"

            # Alice plays turn 1 ("1" -> "alice-1"), then turn 3 ("alice-2") to win.
            # Also feed an invalid choice ("99") before her second play to prove re-prompting.
            alice_in, alice_out, alice_prompts = _make_scripted_io(
                ["1", "99", "alice-2"]
            )
            # Bob plays turn 2 by exact card_id ("bob-1"); his input_fn must not be
            # invoked until Alice finishes turn 1 and Bob becomes active.
            bob_in, bob_out, bob_prompts = _make_scripted_io(["bob-1"])

            results: dict[str, GameSessionUIResult] = {}
            errors: list[BaseException] = []

            def _run_alice() -> None:
                try:
                    controller = TableEventController(
                        c_alice,
                        input_fn=alice_in,
                        output_fn=alice_out.append,
                        initial_state=init_alice,
                        receive_timeout=0.1,
                    )
                    assert controller.current_state == init_alice
                    results["alice"] = controller.run()
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            def _run_bob() -> None:
                try:
                    results["bob"] = run_table_session(
                        c_bob,
                        input_fn=bob_in,
                        output_fn=bob_out.append,
                        initial_state=init_bob,
                        receive_timeout=0.1,
                    )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            t_alice = threading.Thread(target=_run_alice, name="e2e-alice")
            t_bob = threading.Thread(target=_run_bob, name="e2e-bob")
            t_alice.start()
            t_bob.start()
            t_alice.join(timeout=5.0)
            t_bob.join(timeout=5.0)

            assert not t_alice.is_alive()
            assert not t_bob.is_alive()
            assert errors == []

            assert len(alice_prompts) == 3
            assert len(bob_prompts) == 1

            expected_go = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert results["alice"].game_over == expected_go
            assert results["alice"].disconnected is False
            assert results["alice"].quit_requested is False
            assert results["bob"].game_over == expected_go
            assert results["bob"].disconnected is False
            assert results["bob"].quit_requested is False

            # Verify UI outputs on both clients
            assert any("Invalid card selection" in line for line in alice_out)
            assert any("Not your turn" in line for line in alice_out)
            assert any("YOU WIN! (Alice (player-1))" in line for line in alice_out)

            assert any("Not your turn" in line for line in bob_out)
            assert any("Winner is Alice (player-1)." in line for line in bob_out)
            assert any("Table Pile: 1 card(s) | Top Card: alice-1" in line for line in bob_out)
            assert lobby.phase is GamePhase.FINISHED

        assert _wait_until(
            lambda: (
                router.game_over_coordinator is not None
                and router.game_over_coordinator.handled
                and not server.is_running
            ),
            timeout=3.0,
        )
        assert router.game_over_coordinator.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_local_turn_drains_queued_game_over_before_send_and_on_connection_closed() -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1", "a2"],
    )
    forfeit_go = {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    class _PollableTableClient(_FakeTableClient):
        def __init__(
            self,
            *,
            pre_send_msgs: list[WireMessage] | None = None,
            on_send_msgs: list[WireMessage] | None = None,
            send_error: Exception | None = None,
        ) -> None:
            super().__init__(player_id="player-1", send_error=send_error)
            self._poll_batches: deque[list[WireMessage]] = deque(
                [list(pre_send_msgs or []), list(on_send_msgs or [])]
            )

        def poll_messages(self) -> list[WireMessage]:
            if not self._poll_batches:
                return []
            return self._poll_batches.popleft()

    # Case 1: GAME_OVER arrives while waiting at input_fn (drained before the play is sent)
    c_pre = _PollableTableClient(
        pre_send_msgs=[WireMessage(MessageType.GAME_OVER, forfeit_go)]
    )
    in_pre, out_pre, _ = _make_scripted_io(["99"])
    res_pre = run_table_session(
        c_pre,  # type: ignore[arg-type]
        input_fn=in_pre,
        output_fn=out_pre.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert c_pre.sent_cards == []
    assert res_pre.game_over == forfeit_go
    assert res_pre.disconnected is False
    assert sum("================== GAME OVER ==================" in line for line in out_pre) == 1

    # Case 2: GAME_OVER queued when sending the play raises ConnectionClosedError
    finished_state = _make_state_payload(
        phase="FINISHED",
        local_id="player-1",
        hand_ids=["a1", "a2"],
        active_player_id=None,
        winner_id="player-1",
        reason="insufficient_players",
    )
    c_closed = _PollableTableClient(
        pre_send_msgs=[],
        on_send_msgs=[
            WireMessage(MessageType.STATE_UPDATE, finished_state),
            WireMessage(MessageType.GAME_OVER, forfeit_go),
        ],
        send_error=ConnectionClosedError("socket closed"),
    )
    in_closed, out_closed, _ = _make_scripted_io(["1"])
    res_closed = run_table_session(
        c_closed,  # type: ignore[arg-type]
        input_fn=in_closed,
        output_fn=out_closed.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_closed.game_over == forfeit_go
    assert res_closed.last_state == finished_state
    assert res_closed.disconnected is False
    assert sum("================== GAME OVER ==================" in line for line in out_closed) == 1
    assert not any("Disconnected from server." in line for line in out_closed)

    # Case 3: ConnectionClosedError with only STATE_UPDATE(FINISHED) synthesizes GAME_OVER once
    c_synth = _PollableTableClient(
        pre_send_msgs=[],
        on_send_msgs=[WireMessage(MessageType.STATE_UPDATE, finished_state)],
        send_error=ConnectionClosedError("socket closed"),
    )
    c_synth.is_connected = False
    in_synth, out_synth, _ = _make_scripted_io(["1"])
    res_synth = run_table_session(
        c_synth,  # type: ignore[arg-type]
        input_fn=in_synth,
        output_fn=out_synth.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_synth.game_over == {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    assert res_synth.disconnected is True
    assert sum("================== GAME OVER ==================" in line for line in out_synth) == 1

    # Case 4: STATE_UPDATE switching turn to opponent arrives while waiting at input_fn
    opp_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-2",
        hand_ids=["a1", "a2"],
    )
    c_turn_changed = _PollableTableClient(
        pre_send_msgs=[WireMessage(MessageType.STATE_UPDATE, opp_turn)]
    )
    c_turn_changed._incoming.append(WireMessage(MessageType.GAME_OVER, forfeit_go))
    in_tc, out_tc, _ = _make_scripted_io(["1"])
    res_tc = run_table_session(
        c_turn_changed,  # type: ignore[arg-type]
        input_fn=in_tc,
        output_fn=out_tc.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert c_turn_changed.sent_cards == []
    assert res_tc.game_over == forfeit_go
    assert any("Not your turn" in line for line in out_tc)


def test_real_tcp_active_player_at_prompt_receives_forfeit_game_over_on_disconnect_close() -> None:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        game_name="ui-forfeit-at-prompt-e2e",
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(config)
    engine = FakeGameEngine(
        config=config,
        hands={"player-1": ["alice-1", "alice-2"], "player-2": ["bob-1", "bob-2"]},
    )
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        shutdown_mode=ShutdownMode.CLOSE,
    )
    assert router.game_over_coordinator is not None

    server.start()
    try:
        c_alice = CardyClient()
        c_bob = CardyClient()
        try:
            c_alice.connect(server.host, server.port, "Alice")
            c_bob.connect(server.host, server.port, "Bob")
            _recv_until_type(c_alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(c_bob, MessageType.LOBBY_UPDATE)
            c_alice.poll_messages()
            c_bob.poll_messages()

            c_alice.send_start_game()
            init_alice = _recv_until_type(c_alice, MessageType.STATE_UPDATE).payload
            _recv_until_type(c_bob, MessageType.STATE_UPDATE)
            assert init_alice["active_player_id"] == "player-1"

            alice_at_prompt = threading.Event()
            server_closed_after_forfeit = threading.Event()
            alice_out: list[str] = []
            alice_result: dict[str, GameSessionUIResult] = {}
            errors: list[BaseException] = []

            def _alice_input(prompt: str) -> str:
                alice_out.append(prompt)
                alice_at_prompt.set()
                assert server_closed_after_forfeit.wait(timeout=5.0)
                return "1"

            def _run_alice() -> None:
                try:
                    alice_result["res"] = run_table_session(
                        c_alice,
                        input_fn=_alice_input,
                        output_fn=alice_out.append,
                        initial_state=init_alice,
                        receive_timeout=0.05,
                    )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            t_alice = threading.Thread(target=_run_alice, name="e2e-forfeit-alice")
            t_alice.start()

            assert alice_at_prompt.wait(timeout=5.0)
            # Simulate abrupt opponent socket drop while Alice is blocked at input_fn
            if c_bob._sock is not None:
                c_bob._sock.close()
            c_bob.close()

            assert _wait_until(
                lambda: (
                    router.game_over_coordinator is not None
                    and router.game_over_coordinator.handled
                    and not server.is_running
                ),
                timeout=5.0,
            )
            assert router.game_over_coordinator.wait_for_shutdown(timeout=5.0)
            assert _wait_until(
                lambda: (
                    not c_alice.is_connected
                    and not server.is_running
                    and not any(
                        t.name.startswith("cardy-server-")
                        or t.name.startswith("cardy-gameover-")
                        for t in _active_cardy_threads()
                    )
                ),
                timeout=5.0,
            )
            server_closed_after_forfeit.set()

            t_alice.join(timeout=5.0)
            assert not t_alice.is_alive()
            assert errors == []

            res = alice_result["res"]
            assert res.game_over == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert res.disconnected is False
            assert res.quit_requested is False
            assert sum("================== GAME OVER ==================" in line for line in alice_out) == 1
            assert any("YOU WIN! (Alice (player-1))" in line for line in alice_out)
            assert not any("Disconnected from server." in line for line in alice_out)
        finally:
            c_bob.close()
            c_alice.close()

        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_quit_and_eof_drain_queued_game_over_without_swallowing_non_terminal_quit() -> None:
    own_turn = _make_state_payload(
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1", "a2"],
    )
    forfeit_go = {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    finished_state = _make_state_payload(
        phase="FINISHED",
        local_id="player-1",
        hand_ids=["a1", "a2"],
        active_player_id=None,
        winner_id="player-1",
        reason="insufficient_players",
    )
    updated_playing_state = _make_state_payload(
        phase="PLAYING",
        local_id="player-1",
        active_player_id="player-1",
        hand_ids=["a1"],
        top_card_id="a2",
        table_count=1,
    )

    class _PollableQuitClient(_FakeTableClient):
        def __init__(self, queued: list[WireMessage]) -> None:
            super().__init__(player_id="player-1")
            self._queued = list(queued)

        def poll_messages(self) -> list[WireMessage]:
            drained = list(self._queued)
            self._queued.clear()
            return drained

    # 1. "q" with queued [GAME_OVER] returns game_over, quit_requested=False, 1 banner
    c_q_go = _PollableQuitClient([WireMessage(MessageType.GAME_OVER, forfeit_go)])
    in_q_go, out_q_go, _ = _make_scripted_io(["q"])
    res_q_go = run_table_session(
        c_q_go,  # type: ignore[arg-type]
        input_fn=in_q_go,
        output_fn=out_q_go.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_q_go.game_over == forfeit_go
    assert res_q_go.quit_requested is False
    assert res_q_go.disconnected is False
    assert sum("================== GAME OVER ==================" in line for line in out_q_go) == 1

    # 2. "q" with queued [STATE_UPDATE(FINISHED), GAME_OVER] returns game_over, quit_requested=False, 1 banner
    c_q_fin_go = _PollableQuitClient(
        [
            WireMessage(MessageType.STATE_UPDATE, finished_state),
            WireMessage(MessageType.GAME_OVER, forfeit_go),
        ]
    )
    in_q_fin, out_q_fin, _ = _make_scripted_io(["q"])
    res_q_fin = run_table_session(
        c_q_fin_go,  # type: ignore[arg-type]
        input_fn=in_q_fin,
        output_fn=out_q_fin.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_q_fin.game_over == forfeit_go
    assert res_q_fin.last_state == finished_state
    assert res_q_fin.quit_requested is False
    assert sum("================== GAME OVER ==================" in line for line in out_q_fin) == 1

    # 3. "q" with only non-terminal [STATE_UPDATE(PLAYING), ERROR] honors quit ("q" not swallowed)
    c_q_non_term = _PollableQuitClient(
        [
            WireMessage(MessageType.STATE_UPDATE, updated_playing_state),
            WireMessage(MessageType.ERROR, {"code": "WARN", "message": "Sync notice."}),
        ]
    )
    in_q_nt, out_q_nt, prompts_q_nt = _make_scripted_io(["q"])
    res_q_nt = run_table_session(
        c_q_non_term,  # type: ignore[arg-type]
        input_fn=in_q_nt,
        output_fn=out_q_nt.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert len(prompts_q_nt) == 1
    assert res_q_nt.quit_requested is True
    assert res_q_nt.game_over is None
    assert res_q_nt.last_state == updated_playing_state
    assert "Exiting table session." in out_q_nt

    # 4. EOFError with queued [GAME_OVER] returns game_over, quit_requested=False, 1 banner
    c_eof_go = _PollableQuitClient([WireMessage(MessageType.GAME_OVER, forfeit_go)])
    in_eof_go, out_eof_go, _ = _make_scripted_io([EOFError()])
    res_eof_go = run_table_session(
        c_eof_go,  # type: ignore[arg-type]
        input_fn=in_eof_go,
        output_fn=out_eof_go.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_eof_go.game_over == forfeit_go
    assert res_eof_go.quit_requested is False
    assert res_eof_go.disconnected is False
    assert sum("================== GAME OVER ==================" in line for line in out_eof_go) == 1

    # 5. EOFError with only non-terminal [STATE_UPDATE(PLAYING), ERROR] exits cleanly (never loops)
    c_eof_nt = _PollableQuitClient(
        [
            WireMessage(MessageType.STATE_UPDATE, updated_playing_state),
            WireMessage(MessageType.ERROR, {"code": "WARN", "message": "Sync notice."}),
        ]
    )
    in_eof_nt, out_eof_nt, prompts_eof_nt = _make_scripted_io([EOFError()])
    res_eof_nt = run_table_session(
        c_eof_nt,  # type: ignore[arg-type]
        input_fn=in_eof_nt,
        output_fn=out_eof_nt.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert len(prompts_eof_nt) == 1
    assert res_eof_nt.quit_requested is True
    assert res_eof_nt.game_over is None
    assert res_eof_nt.last_state == updated_playing_state
    assert "\nExiting table session." in out_eof_nt

    # 6. KeyboardInterrupt remains immediate quit even if GAME_OVER is queued
    c_kb_go = _PollableQuitClient([WireMessage(MessageType.GAME_OVER, forfeit_go)])
    in_kb_go, out_kb_go, _ = _make_scripted_io([KeyboardInterrupt()])
    res_kb_go = run_table_session(
        c_kb_go,  # type: ignore[arg-type]
        input_fn=in_kb_go,
        output_fn=out_kb_go.append,
        initial_state=own_turn,
        receive_timeout=0.05,
    )
    assert res_kb_go.quit_requested is True
    assert res_kb_go.game_over is None
    assert "\nExiting table session." in out_kb_go


def test_real_tcp_active_player_entering_quit_at_prompt_receives_forfeit_game_over_on_disconnect_close() -> None:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        game_name="ui-forfeit-quit-at-prompt-e2e",
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(config)
    engine = FakeGameEngine(
        config=config,
        hands={"player-1": ["alice-1", "alice-2"], "player-2": ["bob-1", "bob-2"]},
    )
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        shutdown_mode=ShutdownMode.CLOSE,
    )
    assert router.game_over_coordinator is not None

    server.start()
    try:
        c_alice = CardyClient()
        c_bob = CardyClient()
        try:
            c_alice.connect(server.host, server.port, "Alice")
            c_bob.connect(server.host, server.port, "Bob")
            _recv_until_type(c_alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(c_bob, MessageType.LOBBY_UPDATE)
            c_alice.poll_messages()
            c_bob.poll_messages()

            c_alice.send_start_game()
            init_alice = _recv_until_type(c_alice, MessageType.STATE_UPDATE).payload
            _recv_until_type(c_bob, MessageType.STATE_UPDATE)
            assert init_alice["active_player_id"] == "player-1"

            alice_at_prompt = threading.Event()
            server_closed_after_forfeit = threading.Event()
            alice_out: list[str] = []
            alice_result: dict[str, GameSessionUIResult] = {}
            errors: list[BaseException] = []

            def _alice_input(prompt: str) -> str:
                alice_out.append(prompt)
                alice_at_prompt.set()
                assert server_closed_after_forfeit.wait(timeout=5.0)
                return "q"

            def _run_alice() -> None:
                try:
                    alice_result["res"] = run_table_session(
                        c_alice,
                        input_fn=_alice_input,
                        output_fn=alice_out.append,
                        initial_state=init_alice,
                        receive_timeout=0.05,
                    )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            t_alice = threading.Thread(target=_run_alice, name="e2e-forfeit-quit-alice")
            t_alice.start()

            assert alice_at_prompt.wait(timeout=5.0)
            if c_bob._sock is not None:
                c_bob._sock.close()
            c_bob.close()

            assert _wait_until(
                lambda: (
                    router.game_over_coordinator is not None
                    and router.game_over_coordinator.handled
                    and not server.is_running
                ),
                timeout=5.0,
            )
            assert router.game_over_coordinator.wait_for_shutdown(timeout=5.0)
            assert _wait_until(
                lambda: (
                    not c_alice.is_connected
                    and not server.is_running
                    and not any(
                        t.name.startswith("cardy-server-")
                        or t.name.startswith("cardy-gameover-")
                        for t in _active_cardy_threads()
                    )
                ),
                timeout=5.0,
            )
            server_closed_after_forfeit.set()

            t_alice.join(timeout=5.0)
            assert not t_alice.is_alive()
            assert errors == []

            res = alice_result["res"]
            assert res.game_over == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert res.disconnected is False
            assert res.quit_requested is False
            assert sum("================== GAME OVER ==================" in line for line in alice_out) == 1
            assert any("YOU WIN! (Alice (player-1))" in line for line in alice_out)
            assert not any("Exiting table session." in line for line in alice_out)
            assert not any("Disconnected from server." in line for line in alice_out)
        finally:
            c_bob.close()
            c_alice.close()

        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


@pytest.mark.parametrize("pass_input", ["pass", "PASS", "  Pass  "])
def test_pass_command_sends_pass_action_and_waits_for_state(pass_input: str) -> None:
    first = _make_state_payload(active_player_id="player-1", hand_ids=["a1", "a2"])
    nxt = _make_state_payload(active_player_id="player-2", hand_ids=["a1", "a2"])
    client = _FakeTableClient(
        player_id="player-1",
        incoming=[WireMessage(MessageType.STATE_UPDATE, nxt)],
    )
    input_fn, outputs, prompts = _make_scripted_io([pass_input])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=first,
        receive_timeout=0.05,
    )

    assert client.pass_count == 1
    assert client.sent_cards == []
    assert not any("Invalid card selection" in line for line in outputs)
    assert "'pass'" in prompts[0]
    assert result.quit_requested is False


def test_pass_command_works_with_empty_hand() -> None:
    first = _make_state_payload(active_player_id="player-1", hand_ids=[])
    nxt = _make_state_payload(active_player_id="player-2", hand_ids=[])
    client = _FakeTableClient(
        player_id="player-1",
        incoming=[WireMessage(MessageType.STATE_UPDATE, nxt)],
    )
    input_fn, outputs, prompts = _make_scripted_io(["pass"])

    run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=first,
        receive_timeout=0.05,
    )

    assert client.pass_count == 1
    assert "'pass'" in prompts[0]
    assert not any("Invalid selection" in line for line in outputs)


def test_pass_error_reply_is_shown_and_prompt_returns() -> None:
    state = _make_state_payload(active_player_id="player-1", hand_ids=["a1", "a2"])
    client = _FakeTableClient(
        player_id="player-1",
        incoming=[
            WireMessage(
                MessageType.ERROR,
                {"code": "INVALID_ACTION", "message": "Cannot pass on an empty table."},
            ),
        ],
    )
    input_fn, outputs, prompts = _make_scripted_io(["pass", "q"])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=state,
        receive_timeout=0.05,
    )

    assert client.pass_count == 1
    assert any("Cannot pass on an empty table." in line for line in outputs)
    assert len(prompts) == 2
    assert result.quit_requested is True


def test_pass_send_failure_reports_and_reprompts() -> None:
    state = _make_state_payload(active_player_id="player-1", hand_ids=["a1"])
    client = _FakeTableClient(
        player_id="player-1",
        send_error=ClientError("boom", code="SEND_FAIL"),
    )
    input_fn, outputs, prompts = _make_scripted_io(["pass", "q"])

    result = run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=state,
        receive_timeout=0.05,
    )

    assert client.pass_count == 0
    assert any("boom" in line for line in outputs)
    assert len(prompts) == 2
    assert result.quit_requested is True


def test_playing_a_labeled_card_by_index_sends_its_card_id() -> None:
    state = _make_state_payload(active_player_id="player-1", hand_ids=["c1", "c2"])
    state["you"]["hand"] = [
        {"card_id": "c1", "display": {"short_label": "10S"}},
        {"card_id": "c2", "display": {"short_label": "QH"}},
    ]
    nxt = _make_state_payload(active_player_id="player-2", hand_ids=["c1"])
    client = _FakeTableClient(
        player_id="player-1",
        incoming=[WireMessage(MessageType.STATE_UPDATE, nxt)],
    )
    input_fn, outputs, _prompts = _make_scripted_io(["2"])

    run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=state,
        receive_timeout=0.05,
    )

    assert any("  1. 10S" in line and "  2. QH" in line for line in outputs)
    assert client.sent_cards == ["c2"]
    assert client.pass_count == 0


def _labeled_turn(cards: list[tuple[str, str, str]]) -> dict[str, Any]:
    payload = _make_state_payload(hand_ids=[c[0] for c in cards])
    payload["you"]["hand"] = [
        {
            "card_id": cid,
            "attributes": {"rank": rank, "suit": suit},
            "display": {"short_label": f"{rank}{suit[0].upper()}"},
        }
        for cid, rank, suit in cards
    ]
    return payload


def _run_labeled(responses: list[str], cards: list[tuple[str, str, str]]):
    game_over = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    client = _ScriptedTimeoutClient(
        player_id="player-1",
        steps=[(WireMessage(MessageType.GAME_OVER, game_over), True)],
    )
    input_fn, outputs, _ = _make_scripted_io(responses)
    run_table_session(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=_labeled_turn(cards),
        receive_timeout=0.05,
    )
    return client, outputs


def test_local_turn_accepts_displayed_card_label() -> None:
    client, _ = _run_labeled(
        ["10s"], [("c-1", "10", "spades"), ("c-2", "K", "hearts")]
    )
    assert client.sent_cards == ["c-1"]


def test_local_turn_rejects_ambiguous_label_then_accepts_index() -> None:
    client, outputs = _run_labeled(
        ["10S", "2"], [("c-1", "10", "spades"), ("c-2", "10", "spades")]
    )
    assert client.sent_cards == ["c-2"]
    assert len([line for line in outputs if "ambiguous" in line]) == 1


# A made-up game: actions the console has never heard of.
_ZAP = _action("zap", "Zap Two", ["a1", "a2"], 2, 2)
_TOSS = _action("toss", "Toss", ["a1", "a2", "a3"], 1, 1)
_HUM = _action("hum", "Hum Loudly")
_BID = _action(
    "bid",
    "Place Bid",
    params={
        "amount": {"type": "integer", "label": "How much", "min": 1, "max": 9},
        "mode": {"type": "option", "options": [{"value": "hi", "label": "High"}]},
        "sure": {"type": "boolean"},
        "note": {"type": "string", "required": False},
    },
)


def _made_up_turn(*actions: dict[str, Any]) -> dict[str, Any]:
    state = _make_state_payload(hand_ids=["a1", "a2", "a3"])
    state["you"]["available_actions"] = list(actions)
    return state


def _play_console(
    state: dict[str, Any], responses: list[str], client: Any = None
) -> tuple[Any, list[str], list[str]]:
    client = client or _FakeTableClient()
    input_fn, outputs, prompts = _make_scripted_io([*responses, "q"])
    run_table_session(
        client,
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=state,
        receive_timeout=0.05,
    )
    return client, outputs, prompts


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        (["1"], ("toss", {"card_ids": ["a1"]})),
        (["1, a2"], ("zap", {"card_ids": ["a1", "a2"]})),
        (["1,2,3"], ("zap", {"card_ids": ["a1", "a2", "a3"]})),
        (["HUM"], ("hum", {})),
        (["hum loudly"], ("hum", {})),
        (["zap two 1,3"], ("zap", {"card_ids": ["a1", "a3"]})),
        (["toss a2"], ("toss", {"card_ids": ["a2"]})),
        (["zap", "2,3"], ("zap", {"card_ids": ["a2", "a3"]})),
    ],
)
def test_typed_input_becomes_the_listed_action(
    typed: list[str], sent: tuple[str, dict[str, Any]]
) -> None:
    client, _, _ = _play_console(_made_up_turn(_ZAP, _TOSS, _HUM), typed)
    assert client.sent == [sent]


@pytest.mark.parametrize(
    "typed", ["", "pass", "play 1", "hum 1", "toss 9", "1,1", "1,", "zap nothing"]
)
def test_wrong_typing_hints_and_sends_nothing(typed: str) -> None:
    client, outputs, prompts = _play_console(_made_up_turn(_ZAP, _TOSS, _HUM), [typed])
    assert client.sent == []
    assert any(line.startswith("Invalid") for line in outputs)
    assert len(prompts) == 2


def test_required_parameters_are_asked_by_label_and_checked() -> None:
    client, outputs, prompts = _play_console(
        _made_up_turn(_BID), ["bid", "ten", "12", "5", "High", "maybe", "y"]
    )
    assert client.sent == [("bid", {"amount": 5, "mode": "hi", "sure": True})]
    assert prompts[1].startswith("How much")
    assert sum(line.startswith("Invalid") for line in outputs) == 3


def _choice_turn(player_id: str) -> dict[str, Any]:
    state = _make_state_payload()
    state["you"]["available_actions"] = []
    state["pending_choice"] = {
        "choice_id": "shape",
        "player_id": player_id,
        "prompt": "Pick a shape",
        "options": [
            {"value": "o", "label": "Circle", "accent_hex": None},
            {"value": "sq", "label": "Square", "accent_hex": None},
        ]
        if player_id == "player-1"
        else [],
    }
    return state


@pytest.mark.parametrize("typed", ["2", "sq", "square"])
def test_open_choice_is_answered_with_choose(typed: str) -> None:
    client, outputs, _ = _play_console(_choice_turn("player-1"), ["3", typed])
    assert client.sent == [("choose", {"choice_id": "shape", "value": "sq"})]
    screen = "\n".join(outputs)
    assert "Pick a shape" in screen
    assert "2. Square" in screen


def test_other_players_choice_is_waited_for_even_on_active_turn() -> None:
    input_fn, outputs, prompts = _make_scripted_io([])
    run_table_session(
        _FakeTableClient(),  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_state=_choice_turn("player-2"),
        receive_timeout=0.05,
    )
    assert prompts == []
    assert "Waiting for Bob: Pick a shape" in "\n".join(outputs)


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        (["hum"], [("hum", {})]),
        (["Hum Loudly"], [("hum", {})]),
        # A simple action takes no cards, so none of these is a move.
        (["1"], []),
        (["a1"], []),
        (["1,2"], []),
        (["hum 1"], []),
    ],
)
def test_simple_action_never_sends_cards(
    typed: list[str], sent: list[tuple[str, dict[str, Any]]]
) -> None:
    client, outputs, prompts = _play_console(_made_up_turn(_HUM), typed)
    assert client.sent == sent
    if not sent:
        assert len(prompts) == 2
        assert any(line.startswith("Invalid") for line in outputs)


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        ("shed", [("shed", {})]),
        ("1", [("shed", {"card_ids": ["a1"]})]),
        ("shed a2", [("shed", {"card_ids": ["a2"]})]),
    ],
)
def test_card_action_that_needs_no_card_takes_one_or_none(
    typed: str, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    shed = _action("shed", "Shed", ["a1", "a2"], 0, 1, kind="card_selection")
    client, _, _ = _play_console(_made_up_turn(_HUM, shed), [typed])
    assert client.sent == sent


@pytest.mark.parametrize("typed", [["bid", "5"], ["hum"], ["1"]])
def test_state_arriving_while_typing_discards_the_move(typed: list[str]) -> None:
    class _LateState(_FakeTableClient):
        polls = 0

        def poll_messages(self) -> list[WireMessage]:
            self.polls += 1
            if self.polls != len(typed):
                return []
            return [WireMessage(MessageType.STATE_UPDATE, _made_up_turn(_BID, _HUM, _TOSS))]

    client, _, _ = _play_console(_made_up_turn(_BID, _HUM, _TOSS), typed, _LateState())
    assert client.sent == []


def test_server_text_printed_by_the_input_loop_has_no_control_codes() -> None:
    bad = "\x1b[2J\u202e"
    action = _action(
        "aim",
        f"Aim{bad}",
        ["a1"],
        1,
        1,
        params={
            "at": {"type": "option", "label": f"At{bad}", "options": [
                {"value": "x", "label": f"Moon{bad}"}
            ]}
        },
    )
    client, outputs, _ = _play_console(_made_up_turn(action), ["aim[2J", "a1", "moon[2J"])
    assert client.sent == [("aim", {"card_ids": ["a1"], "at": "x"})]
    assert not any("\x1b" in line or "\u202e" in line for line in outputs)
