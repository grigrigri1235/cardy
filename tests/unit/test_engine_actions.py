"""Generic actions through the real engine: routing, last_action, custom_state (#66, #68, #69)."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, OutOfTurnError
from cardy.engine import rules
from cardy.engine.adapter import make_engine
from cardy.engine.model import clear_table, make_state, with_custom_state

def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def passing(player_id: str) -> GameAction:
    return GameAction(player_id, "pass", {})


PLAYERS = [("p1", "Ann"), ("p2", "Ben"), ("p3", "Cy")]

PLAY = {"min_cards": 1, "max_cards": 2, "effects": [{"do": "move_cards"}]}
PASS = {"counts_as_turn": False, "effects": []}


def rules_config(play_spec: dict = PLAY, **values: object) -> GameConfig:
    """A game with a ``play`` and a ``pass`` that the default rules don't have."""
    values = {"deck_size": 12, "initial_hand_size": 3, "min_players": 2, "max_players": 4, **values}
    return GameConfig(rules={"actions": {"play": play_spec, "pass": PASS}}, **values)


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
def test_real_engine_with_default_rules_rejects_other_actions(kind: str) -> None:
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
    done = rules.handle_action(state, play("p1", "c1"))
    assert done.phase is GamePhase.FINISHED
    assert done.last_action.player_id == "p1"


def test_pass_and_multi_card_play_record_with_json_rules() -> None:
    state = make_state(
        config=rules_config(), players=[("p1", "Ann", ["c1", "c2", "c3"]), ("p2", "Ben", ["c4"])]
    )
    played = rules.handle_action(state, play("p1", "c3", "c1"))
    assert [c.card_id for c in played.last_action.cards] == ["c3", "c1"]
    passed = rules.handle_action(played, passing("p2"))
    assert (passed.last_action.player_id, passed.last_action.action_type) == ("p2", "pass")
    assert passed.last_action.cards == ()
    assert passed.turn_number == played.turn_number


def test_last_action_survives_a_sub_round_reset() -> None:
    reset = {**PLAY, "effects": [{"do": "move_cards"}, {"do": "clear_pile", "pile": "table"}]}
    state = make_state(
        config=rules_config(reset), players=[("p1", "Ann", ["c1", "c2"]), ("p2", "Ben", ["c3"])]
    )
    after = rules.handle_action(state, play("p1", "c1"))
    assert after.table.cards == ()
    assert [c.card_id for c in after.last_action.cards] == ["c1"]


def test_removing_the_last_actor_clears_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["c3"]), ("p3", "C", ["c4"])])
    played = rules.handle_action(state, play("p1", "c1"))
    assert rules.remove_player(played, "p1").last_action is None


def test_removing_another_player_keeps_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["c3"]), ("p3", "C", ["c4"])])
    played = rules.handle_action(state, play("p1", "c1"))
    assert rules.remove_player(played, "p3").last_action == played.last_action


def test_removal_after_game_over_keeps_last_action() -> None:
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"])])
    done = rules.handle_action(state, play("p1", "c1"))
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
    rules.handle_action(state, play("p1", "c1"))
    with pytest.raises(InvalidActionError):
        rules.handle_action(state, passing("p1"))
    assert (state.players, state.table, state.last_action, dict(state.custom_state)) == snapshot


def test_game_action_payload_is_frozen() -> None:
    action = play("p1", "c1")
    with pytest.raises(TypeError):
        action.payload["card_ids"] = ()  # type: ignore[index]
    assert action.payload["card_ids"] == ("c1",)


def test_a_pass_without_effects_only_moves_the_turn() -> None:
    engine = make_engine(rules_config(shuffle_seed=1))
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
