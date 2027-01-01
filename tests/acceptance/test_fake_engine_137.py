"""#137: the updated ``fake_engine`` double, through the router."""

from __future__ import annotations

import pytest

from cardy.contracts.errors import InvalidActionError
from tests.acceptance.t4_harness import session, start
from tests.doubles.fake_engine import FakeGameEngine

HANDS = {"player-1": ["a1", "a2"], "player-2": ["b1"], "player-3": ["c1"]}
PLAY = {
    "action_type": "play", "kind": "card_selection", "style": "primary",
    "label": "Play Card", "playable_card_ids": ["a1", "a2"],
    "min_cards": 1, "max_cards": 2, "params_schema": None,
    "choice_id": None, "options": [],
}
PASS = {
    "action_type": "pass", "kind": "simple", "style": "secondary",
    "label": "Pass", "playable_card_ids": [],
    "min_cards": None, "max_cards": None, "params_schema": None,
    "choice_id": None, "options": [],
}


def test_fake_engine_publishes_play_and_pass_to_the_active_player_only() -> None:
    with session(FakeGameEngine(hands=HANDS)) as players:
        states = start(players)
    assert states[0]["you"].get("available_actions") == [PLAY, PASS]
    assert states[1]["you"]["available_actions"] == []
    assert states[2]["you"]["available_actions"] == []
    for state in states:
        assert all("has_" "passed" not in p for p in state["players"])


def test_fake_engine_accepts_card_display() -> None:
    engine = FakeGameEngine(hands=HANDS, card_display={"short_template": "X"})
    with session(engine) as players:
        states = start(players)
    assert states[0]["you"]["hand"][0]["display"]["short_label"] == "X"


def test_fake_engine_game_works_through_the_router() -> None:
    with session(FakeGameEngine(hands=HANDS)) as players:
        start(players)
        players[0].action("no-such-action")
        assert players[0].expect("ERROR")["code"] == "INVALID_ACTION"
        players[0].action("play", {"card_ids": ["a1"]})
        for player in players:
            state = player.expect("STATE_UPDATE")
            assert state["active_player_id"] == "player-2"
            zones = {zone["zone_id"]: zone for zone in state["zones"]}
            assert zones["table_pile"]["top_card"]["card_id"] == "a1"


def test_fake_engine_raises_invalid_action_for_other_types() -> None:
    from cardy.contracts.engine import GameAction

    engine = FakeGameEngine(hands=HANDS)
    engine.start_game([("player-1", "Alice"), ("player-2", "Bob")])
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction("player-1", "draw", {}))
