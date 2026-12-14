"""Generic actions through the real engine: routing, last_action, custom_state (#66, #68, #69)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, OutOfTurnError
from cardy.engine import rules
from cardy.engine.adapter import make_engine
from cardy.engine.hooks import DEFAULT_HOOKS
from cardy.engine.model import clear_table, make_state, with_custom_state

def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def passing(player_id: str) -> GameAction:
    return GameAction(player_id, "pass", {})


PLAYERS = [("p1", "Ann"), ("p2", "Ben"), ("p3", "Cy")]


def _engine():
    engine = make_engine(
        GameConfig(deck_size=12, initial_hand_size=3, min_players=2, max_players=4, shuffle_seed=1)
    )
    engine.start_game(PLAYERS)
    return engine


def _hand(engine, player_id):
    player = next(p for p in engine.get_state().players if p.player_id == player_id)
    return [c.card_id for c in player.hand.cards]


def test_one_card_game_action_plays_like_play_card_action() -> None:
    engine = _engine()
    card = _hand(engine, "p1")[0]
    result = engine.handle_action(GameAction("p1", "play", {"card_ids": [card]}))
    assert result.state.table.top_card.card_id == card
    assert result.state.active_player_id == "p2"
    assert result.state.turn_number == 1


@pytest.mark.parametrize("kind", ["pass", "two_cards", "unknown"])
def test_real_engine_with_default_hooks_rejects_other_actions(kind: str) -> None:
    engine = _engine()
    before = engine.get_state()
    held = _hand(engine, "p1")
    action = {
        "pass": GameAction("p1", "pass", {}),
        "two_cards": GameAction("p1", "play", {"card_ids": held[:2]}),
        "unknown": GameAction("p1", "shuffle", {}),
    }[kind]
    with pytest.raises(InvalidActionError):
        engine.handle_action(action)
    assert engine.get_state() is before


def test_pass_out_of_turn_is_out_of_turn() -> None:
    engine = _engine()
    with pytest.raises(OutOfTurnError):
        engine.handle_action(GameAction("p2", "pass", {}))


def test_before_start_any_action_is_invalid() -> None:
    engine = make_engine(GameConfig(deck_size=12, initial_hand_size=3, min_players=2, max_players=4))
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction("p1", "pass", {}))
    assert engine.get_state().phase is GamePhase.LOBBY


# --- last_action (#68) ---------------------------------------------------------


def test_last_action_starts_empty() -> None:
    assert _engine().get_state().last_action is None


def test_play_records_player_username_type_and_cards() -> None:
    engine = _engine()
    card = _hand(engine, "p1")[1]
    last = engine.handle_action(GameAction("p1", "play", {"card_ids": [card]})).state.last_action
    assert (last.player_id, last.username, last.action_type) == ("p1", "Ann", "play")
    assert [c.card_id for c in last.cards] == [card]


def test_rejected_action_keeps_last_action() -> None:
    engine = _engine()
    engine.handle_action(GameAction("p1", "play", {"card_ids": [_hand(engine, "p1")[0]]}))
    before = engine.get_state()
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction("p2", "pass", {}))
    assert engine.get_state() is before
    assert engine.get_state().last_action.player_id == "p1"


def test_winning_play_keeps_last_action_on_finished_state() -> None:
    state = make_state(players=[("p1", "Ann", ["c1"]), ("p2", "Ben", ["c2", "c3"])])
    done = rules.handle_action(state, play("p1", "c1"), DEFAULT_HOOKS)
    assert done.phase is GamePhase.FINISHED
    assert done.last_action.player_id == "p1"


def test_pass_and_multi_card_play_record_with_custom_hooks() -> None:
    state = make_state(players=[("p1", "Ann", ["c1", "c2", "c3"]), ("p2", "Ben", ["c4"])])
    def apply(s, a):
        if a.action_type == "pass":
            return s
        return rules.move_cards_to_table(s, a.player_id, a.payload["card_ids"])

    hooks = replace(DEFAULT_HOOKS, validate_action=lambda s, a: None, apply_action=apply)
    played = rules.handle_action(state, play("p1", "c3", "c1"), hooks)
    assert [c.card_id for c in played.last_action.cards] == ["c3", "c1"]
    passed = rules.handle_action(played, passing("p2"), hooks)
    assert (passed.last_action.player_id, passed.last_action.action_type) == ("p2", "pass")
    assert passed.last_action.cards == ()
    assert passed.turn_number == played.turn_number


def test_last_action_survives_a_sub_round_reset_in_apply_action() -> None:
    state = make_state(players=[("p1", "Ann", ["c1", "c2"]), ("p2", "Ben", ["c3"])])

    def reset_apply(s, a):
        return clear_table(rules.move_cards_to_table(s, a.player_id, a.payload["card_ids"]))

    hooks = replace(DEFAULT_HOOKS, apply_action=reset_apply)
    after = rules.handle_action(state, play("p1", "c1"), hooks)
    assert after.table.cards == ()
    assert [c.card_id for c in after.last_action.cards] == ["c1"]


def test_removing_the_last_actor_clears_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["c3"]), ("p3", "C", ["c4"])])
    played = rules.handle_action(state, play("p1", "c1"), DEFAULT_HOOKS)
    assert rules.remove_player(played, "p1").last_action is None
    assert rules.remove_player_with_hooks(played, "p1", DEFAULT_HOOKS).last_action is None


def test_removing_another_player_keeps_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["c3"]), ("p3", "C", ["c4"])])
    played = rules.handle_action(state, play("p1", "c1"), DEFAULT_HOOKS)
    assert rules.remove_player(played, "p3").last_action == played.last_action
    assert rules.remove_player_with_hooks(played, "p3", DEFAULT_HOOKS).last_action == played.last_action


def test_removal_after_game_over_keeps_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"])])
    done = rules.handle_action(state, play("p1", "c1"), DEFAULT_HOOKS)
    assert rules.remove_player(done, "p1").last_action == done.last_action


# --- custom_state immutability (#69) ---------------------------------------------


def test_custom_state_is_read_only_and_deep_frozen() -> None:
    state = make_state(custom_state={"passed_player_ids": ["p2"], "nested": {"a": [1]}})
    with pytest.raises(TypeError):
        state.custom_state["x"] = 1  # type: ignore[index]
    assert state.custom_state["passed_player_ids"] == ("p2",)
    with pytest.raises(TypeError):
        state.custom_state["nested"]["a"] = 2  # type: ignore[index]


def test_with_custom_state_returns_a_new_state_and_keeps_the_old() -> None:
    state = make_state(custom_state={"keep": 1})
    updated = with_custom_state(state, {"passed_player_ids": ["p1"]})
    assert dict(state.custom_state) == {"keep": 1}
    assert dict(updated.custom_state) == {"keep": 1, "passed_player_ids": ("p1",)}


def test_the_pipeline_never_changes_its_input_state() -> None:
    state = make_state(
        players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["c3"])],
        custom_state={"passed_player_ids": []},
    )
    snapshot = (state.players, state.table, state.last_action, dict(state.custom_state))
    rules.handle_action(state, play("p1", "c1"), DEFAULT_HOOKS)
    with pytest.raises(InvalidActionError):
        rules.handle_action(state, passing("p1"), DEFAULT_HOOKS)
    assert (state.players, state.table, state.last_action, dict(state.custom_state)) == snapshot


def test_game_action_payload_is_frozen() -> None:
    action = play("p1", "c1")
    with pytest.raises(TypeError):
        action.payload["card_ids"] = ()  # type: ignore[index]
    assert action.payload["card_ids"] == ("c1",)


def test_pass_with_only_validate_overridden_keeps_default_apply() -> None:
    config = GameConfig(
        deck_size=12,
        initial_hand_size=3,
        min_players=2,
        max_players=4,
        shuffle_seed=1,
        hooks={"validate_action": "tests.doubles.fake_hooks:validate_action"},
    )
    engine = make_engine(config)
    engine.start_game(PLAYERS)
    before = engine.get_state()
    engine.handle_action(passing("p1"))
    after = engine.get_state()
    last = after.last_action
    assert (last.player_id, last.action_type, last.cards) == ("p1", "pass", ())
    assert after.active_player_id == "p2"
    assert after.turn_number == before.turn_number
    assert after.table == before.table
    assert after.players == before.players
