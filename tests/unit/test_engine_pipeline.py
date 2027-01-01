"""``move_cards_to_table``, the default rules and the checks in front of them (#73, #72)."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import rules
from cardy.engine.model import GameState, make_state
from cardy.interpreter.errors import EffectError
from cardy.interpreter.runtime import RuleInterpreter


def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def passing(player_id: str) -> GameAction:
    return GameAction(player_id, "pass", {})


# --- move_cards_to_table --------------------------------------------------------


def test_move_cards_to_table_keeps_order_and_changes_only_cards() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2", "c3"]), ("p2", "B", ["c4"])])
    moved = rules.move_cards_to_table(state, "p1", ["c3", "c1"])
    assert [c.card_id for c in moved.table.cards] == ["c3", "c1"]
    assert moved.table.top_card.card_id == "c1"
    assert [c.card_id for c in moved.players[0].hand.cards] == ["c2"]
    assert moved.players[1] == state.players[1]
    assert moved.turn_number == state.turn_number
    assert moved.active_player_id == state.active_player_id
    assert state.table.cards == ()


def test_move_cards_to_table_unknown_card_or_player() -> None:
    state = make_state()
    with pytest.raises(InvalidCardError):
        rules.move_cards_to_table(state, "player-1", ["nope"])
    with pytest.raises(InvalidCardError):
        rules.move_cards_to_table(state, "player-1", ["card-001", "card-001"])
    with pytest.raises(PlayerNotFoundError):
        rules.move_cards_to_table(state, "ghost", ["card-001"])


# --- default rules --------------------------------------------------------------


def test_default_rules_reject_pass_and_multi_card() -> None:
    state = make_state()
    with pytest.raises(InvalidActionError):
        rules.handle_action(state, passing("player-1"))
    with pytest.raises(InvalidActionError):
        rules.handle_action(state, play("player-1", "card-001", "card-002"))
    assert rules.handle_action(state, play("player-1", "card-001")) is not None


def test_default_play_moves_one_card() -> None:
    new = rules.handle_action(make_state(), play("player-1", "card-002"))
    assert new.table.top_card.card_id == "card-002"
    assert [c.card_id for c in new.players[0].hand.cards] == ["card-001"]
    assert new.active_player_id == "player-2"
    assert new.turn_number == 1


def test_play_card_matches_default_pipeline() -> None:
    state = make_state()
    assert rules.play_card(state, "player-1", "card-001") == rules.handle_action(
        state, play("player-1", "card-001")
    )


# --- handle_action with JSON rules ----------------------------------------------


def json_state(
    players: list[tuple[str, str, list[str]]],
    *,
    check: str | None = None,
    effects: list[dict] | None = None,
    with_pass: bool = True,
) -> GameState:
    play_spec: dict = {
        "label": "Play",
        "past_tense": "played",
        "min_cards": 1,
        "max_cards": 2,
        "effects": [{"do": "move_cards"}] if effects is None else effects,
    }
    if check is not None:
        play_spec["validate"] = [{"when": check, "error_message": "no"}]
    actions = {"play": play_spec}
    if with_pass:
        actions["pass"] = {"label": "Pass", "past_tense": "passed", "counts_as_turn": False, "effects": []}
    config = GameConfig(
        deck_size=12,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        rules={"actions": actions},
    )
    return make_state(config=config, players=players)


TWO = [("player-1", "A", ["card-001", "card-002"]), ("player-2", "B", ["card-003", "card-004"])]


def test_pass_does_not_count_as_a_turn() -> None:
    new = rules.handle_action(json_state(TWO), passing("player-1"))
    assert new.turn_number == 0
    assert new.active_player_id == "player-2"


@pytest.mark.parametrize(
    ("broken", "error"),
    [
        ({"check": "false"}, InvalidActionError),
        ({"effects": [{"do": "move_cards"}, {"do": "set_turn", "player": "'ghost'"}]}, EffectError),
    ],
)
def test_a_failing_action_leaves_input_state_unchanged(broken: dict, error: type) -> None:
    state = json_state(TWO, **broken)
    snapshot = json_state(TWO, **broken)
    with pytest.raises(error):
        rules.handle_action(state, play("player-1", "card-001"))
    assert state == snapshot


def test_generic_checks_run_before_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[str] = []
    monkeypatch.setattr(RuleInterpreter, "evaluate", lambda *a, **k: log.append("guard"))
    monkeypatch.setattr(RuleInterpreter, "run", lambda *a, **k: log.append("effects"))
    state = json_state(TWO, check="true")
    bad = [
        (play("ghost", "card-001"), PlayerNotFoundError),
        (play("player-2", "card-003"), OutOfTurnError),
        (GameAction("player-1", "dance", {}), InvalidActionError),
        (play("player-1"), InvalidCardError),
        (play("player-1", "card-001", "card-001"), InvalidCardError),
        (play("player-1", "card-003"), InvalidCardError),
        (GameAction("player-1", "play", {}), InvalidCardError),
    ]
    for action, error in bad:
        with pytest.raises(error):
            rules.handle_action(state, action)
    with pytest.raises(InvalidActionError):
        rules.handle_action(make_state(phase=GamePhase.FINISHED), play("player-1", "card-001"))
    assert log == []


def test_multi_card_play_moves_the_cards_in_order() -> None:
    state = json_state([("p1", "A", ["c1", "c2", "c3"]), ("p2", "B", ["c4"])])
    new = rules.handle_action(state, play("p1", "c1", "c2"))
    assert [c.card_id for c in new.table.cards] == ["c1", "c2"]
    assert new.turn_number == 1


def test_offered_actions_are_what_the_guards_accept() -> None:
    state = json_state(
        [("p1", "A", ["c1", "c2"]), ("p2", "B", ["card-002", "c3"])],
        check="card.card_id != 'card-002'",
        with_pass=False,
    )
    new = rules.handle_action(state, play("p1", "c1"))
    assert [(a.action_type, a.playable_card_ids) for a in new.available_actions] == [
        ("play", ("c3",))
    ]
    assert new.last_action.summary == "played"


# --- remove_player --------------------------------------------------------------


def test_removal_passes_the_turn_of_the_active_player() -> None:
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"]), ("p3", "C", ["c3"])])
    new = rules.remove_player(state, "p1")
    assert [p.player_id for p in new.players] == ["p2", "p3"]
    assert new.active_player_id == "p2"


def test_removal_down_to_one_player_ends_the_game() -> None:
    assert rules.remove_player(make_state(), "player-1").end_reason == "insufficient_players"


def test_removal_outside_playing_and_unknown_player() -> None:
    lobby = make_state(phase=GamePhase.LOBBY, players=[("p1", "A"), ("p2", "B")])
    new = rules.remove_player(lobby, "p1")
    assert [p.player_id for p in new.players] == ["p2"]
    with pytest.raises(PlayerNotFoundError):
        rules.remove_player(make_state(), "ghost")
