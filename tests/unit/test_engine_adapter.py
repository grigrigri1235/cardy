"""Unit tests for EngineAdapter / make_engine (cardy.engine.adapter).

The real ``setup`` and ``rules`` functions are Day-1 stubs, so every test here
replaces them with the test-only ``FakeEngineFunctions`` double. The fakes are
patched onto the real modules; the adapter must look the functions up at call
time.
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    ACTION_PASS,
    ACTION_PLAY,
    GameAction,
    EngineResult,
    GameEngineProtocol,
    GamePhase,
    GameStateProtocol,
    PlayCardAction,
)
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidConfigError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import rules, setup
from cardy.engine.adapter import EngineAdapter, make_engine
from cardy.engine.model import Card, GameState
from cardy.interpreter.runtime import EffectRun, RuleInterpreter
from cardy.ui.start_screen import run_start_screen
from tests.doubles.fake_engine_functions import FakeEngineFunctions

ROUND_ONE = [("player-5", "Alice"), ("player-9", "Bob"), ("player-12", "Cara")]
ROUND_TWO = [("player-13", "Dan"), ("player-14", "Eve")]


def _config(**overrides: Any) -> GameConfig:
    values: dict[str, Any] = {
        "deck_size": 12,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
    }
    values.update(overrides)
    return GameConfig(**values)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> FakeEngineFunctions:
    """Replace the stub functions on the real setup/rules modules."""
    fake = FakeEngineFunctions()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def exploding_engine_functions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any call into setup/rules fail loudly."""

    def _explode(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("The adapter must not call setup/rules here.")

    for module, name in (
        (setup, "create_game"),
        (setup, "start_game"),
        (rules, "handle_action"),
        (rules, "next_turn"),
        (rules, "check_end"),
        (rules, "remove_player"),
    ):
        monkeypatch.setattr(module, name, _explode)


def _hands(state: GameStateProtocol) -> dict[str, list[str]]:
    return {p.player_id: [c.card_id for c in p.hand.cards] for p in state.players}


def _active_card(state: GameStateProtocol) -> tuple[str, str]:
    assert state.active_player_id is not None
    return state.active_player_id, _hands(state)[state.active_player_id][0]


def _play_until_finished(engine: EngineAdapter) -> EngineResult:
    for _ in range(100):
        player_id, card_id = _active_card(engine.get_state())
        result = engine.handle_action(PlayCardAction(player_id, card_id))
        if result.game_over:
            return result
    raise AssertionError("Game did not finish.")


# --- factory and state before the first start --------------------------------


def test_make_engine_returns_protocol_engine_without_calling_setup_or_rules(
    exploding_engine_functions: None,
) -> None:
    engine = make_engine(_config())
    assert isinstance(engine, EngineAdapter)
    assert isinstance(engine, GameEngineProtocol)


def test_make_engine_rejects_non_config() -> None:
    with pytest.raises(TypeError):
        make_engine({"deck_size": 12})  # type: ignore[arg-type]


def test_get_state_before_start_is_empty_lobby(exploding_engine_functions: None) -> None:
    config = _config()
    state = make_engine(config).get_state()
    assert isinstance(state, GameStateProtocol)
    assert state == GameState(config=config, phase=GamePhase.LOBBY)
    assert state.players == ()
    assert state.table.top_card is None
    assert state.active_player_id is None
    assert state.winner_id is None


def test_remove_player_before_start_raises_player_not_found(
    exploding_engine_functions: None,
) -> None:
    engine = make_engine(_config())
    with pytest.raises(PlayerNotFoundError):
        engine.remove_player("player-5")
    assert engine.get_state().phase is GamePhase.LOBBY


def test_handle_action_before_start_raises_invalid_action(
    exploding_engine_functions: None,
) -> None:
    engine = make_engine(_config())
    with pytest.raises(InvalidActionError):
        engine.handle_action(PlayCardAction("player-5", "card-001"))
    assert engine.get_state().phase is GamePhase.LOBBY


# --- start_game --------------------------------------------------------------


def test_start_game_runs_create_game_then_start_game(fakes: FakeEngineFunctions) -> None:
    config = _config()
    engine = make_engine(config)

    state = engine.start_game(ROUND_ONE)

    assert [call[0] for call in fakes.calls] == ["create_game", "start_game"]
    assert fakes.calls[0][1] is config
    lobby_state, players = fakes.calls[1][1], fakes.calls[1][2]
    assert lobby_state.phase is GamePhase.LOBBY
    assert players == tuple(ROUND_ONE)
    assert isinstance(fakes.rngs[0], random.Random)

    assert isinstance(state, GameStateProtocol)
    assert state.phase is GamePhase.PLAYING
    assert [(p.player_id, p.username) for p in state.players] == ROUND_ONE
    assert state.active_player_id == "player-5"
    assert engine.get_state() is state


def test_same_seed_gives_same_deal_on_two_starts_of_one_adapter(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config(shuffle_seed=1234))

    first = engine.start_game(ROUND_ONE)
    second = engine.start_game(ROUND_ONE)

    assert _hands(first) == _hands(second)
    assert first.deck == second.deck
    assert fakes.rngs[0] is not fakes.rngs[1]

    unshuffled = [f"card-{i:03d}" for i in range(1, 13)]
    dealt = [cid for cards in _hands(first).values() for cid in cards]
    assert dealt != unshuffled[: len(dealt)]


def test_same_seed_gives_same_deal_across_adapters(fakes: FakeEngineFunctions) -> None:
    first = make_engine(_config(shuffle_seed=77)).start_game(ROUND_ONE)
    second = make_engine(_config(shuffle_seed=77)).start_game(ROUND_ONE)
    other_seed = make_engine(_config(shuffle_seed=78)).start_game(ROUND_ONE)
    assert _hands(first) == _hands(second)
    assert _hands(first) != _hands(other_seed)


def test_rng_is_seeded_from_config_shuffle_seed(fakes: FakeEngineFunctions) -> None:
    engine = make_engine(_config(shuffle_seed=42))
    engine.start_game(ROUND_ONE)
    rng = fakes.rngs[0]
    assert rng is not None
    # The fake shuffled a 12-card list once; replay that on a reference rng.
    reference = random.Random(42)
    reference.shuffle(list(range(12)))
    assert rng.random() == reference.random()


def test_without_seed_every_start_gets_a_new_unseeded_rng(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config(deck_size=52, shuffle_seed=None))
    first = engine.start_game(ROUND_ONE)
    second = engine.start_game(ROUND_ONE)
    assert fakes.rngs[0] is not fakes.rngs[1]
    # 52 cards: two unseeded shuffles being identical is practically impossible.
    assert (_hands(first), first.deck) != (_hands(second), second.deck)


def test_restart_after_game_over_builds_a_fresh_round_with_new_ids(
    fakes: FakeEngineFunctions,
) -> None:
    """RESET mode: the same adapter instance gets a second start_game."""
    engine = make_engine(_config(shuffle_seed=5))
    engine.start_game(ROUND_ONE)
    finished = _play_until_finished(engine)
    assert finished.state.phase is GamePhase.FINISHED

    state = engine.start_game(ROUND_TWO)

    assert state.phase is GamePhase.PLAYING
    assert [p.player_id for p in state.players] == ["player-13", "player-14"]
    assert state.active_player_id == "player-13"
    assert state.winner_id is None
    assert state.end_reason is None
    assert state.turn_number == 0
    assert state.table.cards == ()
    assert all(len(p.hand) == 2 for p in state.players)
    assert len(state.deck) == 12 - 4
    assert engine.get_state() is state

    result = engine.handle_action(PlayCardAction(*_active_card(state)))
    assert result.game_over is False
    assert result.state.active_player_id == "player-14"


def test_restart_while_playing_also_rebuilds_state(fakes: FakeEngineFunctions) -> None:
    engine = make_engine(_config())
    first = engine.start_game(ROUND_ONE)
    engine.handle_action(PlayCardAction(*_active_card(first)))

    state = engine.start_game(ROUND_TWO)

    assert state.phase is GamePhase.PLAYING
    assert [p.player_id for p in state.players] == ["player-13", "player-14"]
    assert state.table.cards == ()
    assert state.turn_number == 0


def test_failed_start_keeps_previous_state(fakes: FakeEngineFunctions) -> None:
    engine = make_engine(_config())
    lobby_state = engine.get_state()
    with pytest.raises(InvalidActionError):
        engine.start_game([("player-5", "Alice")])
    assert engine.get_state() is lobby_state
    with pytest.raises(InvalidActionError):
        engine.handle_action(PlayCardAction("player-5", "card-001"))

    playing = engine.start_game(ROUND_ONE)
    with pytest.raises(InvalidActionError):
        engine.start_game([("player-5", "Alice")])
    assert engine.get_state() is playing


# --- handle_action -----------------------------------------------------------


def test_game_action_play_with_one_card_calls_handle_action(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)
    player_id, card_id = _active_card(started)

    result = engine.handle_action(
        GameAction(player_id, ACTION_PLAY, {"card_ids": [card_id]})
    )

    assert fakes.calls[-1] == ("handle_action", started, player_id, card_id)
    assert engine.get_state() is result.state


@pytest.mark.parametrize("kind", ["two_cards", "pass", "shuffle"])
def test_game_action_unsupported_raises_invalid_action_and_keeps_state(
    fakes: FakeEngineFunctions, kind: str
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)
    player_id, _ = _active_card(started)
    held = _hands(started)[player_id]
    action = {
        "two_cards": GameAction(player_id, ACTION_PLAY, {"card_ids": held[:2]}),
        "pass": GameAction(player_id, ACTION_PASS, {}),
        "shuffle": GameAction(player_id, "shuffle", {}),
    }[kind]
    calls_before = len(fakes.calls)

    with pytest.raises(InvalidActionError):
        engine.handle_action(action)

    assert engine.get_state() is started
    assert len(fakes.calls) == calls_before


def test_handle_action_passes_action_to_handle_action_and_stores_new_state(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)
    player_id, card_id = _active_card(started)

    result = engine.handle_action(PlayCardAction(player_id, card_id))

    assert fakes.calls[-1] == ("handle_action", started, player_id, card_id)
    assert isinstance(result, EngineResult)
    assert result.game_over is False
    assert result.winner_id is None
    assert result.reason is None
    assert result.state.table.top_card == Card(card_id)
    assert result.state.active_player_id == "player-9"
    assert engine.get_state() is result.state
    assert started.table.cards == ()


def test_handle_action_winning_move_maps_to_game_over_result(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config(initial_hand_size=1))
    started = engine.start_game(ROUND_ONE)

    result = engine.handle_action(PlayCardAction(*_active_card(started)))

    assert result.game_over is True
    assert result.winner_id == "player-5"
    assert result.reason == "empty_hand"
    assert result.state.phase is GamePhase.FINISHED
    assert result.state.active_player_id is None
    assert "player-5" in [p.player_id for p in result.state.players]
    assert engine.get_state() is result.state


def test_handle_action_reports_draw_with_end_reason_and_no_winner(
    fakes: FakeEngineFunctions, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine(_config(max_turns=1))
    started = engine.start_game(ROUND_ONE)

    def _draw(state: GameState, *_args: Any) -> GameState:
        return replace(
            state, phase=GamePhase.FINISHED, end_reason="max_turns", active_player_id=None
        )

    monkeypatch.setattr(rules, "handle_action", _draw)
    result = engine.handle_action(PlayCardAction(*_active_card(started)))

    assert result.game_over is True
    assert result.winner_id is None
    assert result.reason == "max_turns"


@pytest.mark.parametrize(
    "player_id,card_id,expected",
    [
        ("player-9", "card-001", OutOfTurnError),
        ("player-5", "no-such-card", InvalidCardError),
        ("player-99", "card-001", PlayerNotFoundError),
    ],
)
def test_handle_action_error_propagates_and_keeps_state(
    fakes: FakeEngineFunctions,
    player_id: str,
    card_id: str,
    expected: type[Exception],
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)
    with pytest.raises(expected):
        engine.handle_action(PlayCardAction(player_id, card_id))
    assert engine.get_state() is started


def test_handle_action_after_game_over_raises_invalid_action(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config(initial_hand_size=1))
    started = engine.start_game(ROUND_ONE)
    finished = engine.handle_action(PlayCardAction(*_active_card(started)))
    with pytest.raises(InvalidActionError):
        engine.handle_action(PlayCardAction("player-9", "card-001"))
    assert engine.get_state() is finished.state


# --- remove_player -----------------------------------------------------------


def test_remove_player_that_does_not_end_game_reports_player_disconnected(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)

    result = engine.remove_player("player-5")

    assert fakes.calls[-1] == ("remove_player", started, "player-5")
    assert result.game_over is False
    assert result.winner_id is None
    assert result.reason == "player_disconnected"
    assert result.state.phase is GamePhase.PLAYING
    assert [p.player_id for p in result.state.players] == ["player-9", "player-12"]
    assert result.state.active_player_id == "player-9"
    assert engine.get_state() is result.state


def test_remove_player_that_ends_game_reports_end_reason_and_winner(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config())
    engine.start_game(ROUND_TWO)

    result = engine.remove_player("player-13")

    assert result.game_over is True
    assert result.winner_id == "player-14"
    assert result.reason == "insufficient_players"
    assert result.state.phase is GamePhase.FINISHED
    assert result.state.active_player_id is None
    assert [p.player_id for p in result.state.players] == ["player-14"]
    assert engine.get_state() is result.state


def test_remove_player_after_game_over_keeps_game_over_and_winner(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config(initial_hand_size=1))
    started = engine.start_game(ROUND_ONE)
    engine.handle_action(PlayCardAction(*_active_card(started)))

    result = engine.remove_player("player-12")

    assert result.game_over is True
    assert result.winner_id == "player-5"
    assert result.reason == "player_disconnected"
    assert [p.player_id for p in result.state.players] == ["player-5", "player-9"]


def test_remove_unknown_player_after_start_raises_and_keeps_state(
    fakes: FakeEngineFunctions,
) -> None:
    engine = make_engine(_config())
    started = engine.start_game(ROUND_ONE)
    with pytest.raises(PlayerNotFoundError):
        engine.remove_player("player-99")
    assert engine.get_state() is started


# --- CLI factory spec ----------------------------------------------------------


def test_remove_player_draws_from_the_rng_of_this_game(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule_set = {
        "actions": {"wait": {"effects": []}},
        "triggers": {"on_player_removed": [{"do": "advance_turn"}]},
    }
    seen: list[object] = []
    real_run = RuleInterpreter.run

    def _run(self: RuleInterpreter, *args: Any, **kwargs: Any) -> EffectRun:
        seen.append(kwargs["rng"].getstate())
        result = real_run(self, *args, **kwargs)
        result.rng.random()
        return result

    monkeypatch.setattr(RuleInterpreter, "run", _run)

    def _two_removals() -> list[object]:
        engine = make_engine(_config(rules=rule_set, shuffle_seed=7))
        engine.start_game([*ROUND_ONE, *ROUND_TWO[:1]])
        seen.clear()
        engine.remove_player("player-5")
        engine.remove_player("player-9")
        return list(seen)

    first, second = _two_removals(), _two_removals()

    assert first == second
    assert len(first) == 2 and first[0] != first[1]


def test_engine_factory_spec_resolves_to_make_engine() -> None:
    from cardy.__main__ import _load_engine_factory

    factory = _load_engine_factory("cardy.engine.adapter:make_engine")
    assert factory is make_engine


# --- hooks are no longer supported (#135) ---------------------------------------


@pytest.mark.parametrize("rule_set", [None, {"actions": {"wait": {"effects": []}}}])
def test_a_config_with_hooks_is_rejected(rule_set: dict | None) -> None:
    config = _config(hooks={"check_end": "os.path:join"}, rules=rule_set)
    with pytest.raises(InvalidConfigError, match="check_end"):
        EngineAdapter(config)


def test_empty_hooks_are_accepted() -> None:
    assert make_engine(_config(hooks={})).get_state().phase is GamePhase.LOBBY


def test_config_without_rules_plays_like_sprint_one() -> None:
    engine = EngineAdapter(_config(initial_hand_size=3, shuffle_seed=1))
    engine.start_game(ROUND_ONE[:2])
    engine.handle_action(PlayCardAction(*_active_card(engine.get_state())))
    active = engine.get_state().active_player_id
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction(active, "pass", {}))
    with pytest.raises(InvalidActionError):
        engine.handle_action(
            GameAction(active, "play", {"card_ids": _hands(engine.get_state())[active][:2]})
        )


def test_hosting_with_hooks_prints_error_not_traceback(tmp_path) -> None:
    cfg = tmp_path / "bad_hooks.json"
    cfg.write_text(
        json.dumps(
            {
                "game_name": "bad",
                "deck_size": 12,
                "initial_hand_size": 3,
                "min_players": 2,
                "max_players": 4,
                "end_condition": "empty_hand",
                "max_turns": None,
                "shuffle_seed": None,
                "hooks": {"check_end": "no_such_module_xyz:f"},
            }
        ),
        encoding="utf-8",
    )
    answers = iter(["1", str(cfg), "Alice", "127.0.0.1", "0", "back", "3"])
    outputs: list[str] = []

    def input_fn(prompt: str = "") -> str:
        outputs.append(prompt)
        return next(answers)

    result = run_start_screen(
        engine_factory=make_engine, input_fn=input_fn, output_fn=outputs.append
    )

    assert result is None
    assert any(
        "Error starting host session" in line and "check_end" in line for line in outputs
    )
