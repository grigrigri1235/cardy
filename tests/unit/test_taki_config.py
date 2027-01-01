"""configs/taki.json played through the real loader and engine (#145)."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import InvalidActionError, InvalidCardError
from cardy.engine.adapter import make_engine
from cardy.engine.model import Card, Deck, Hand, Table
from cardy.engine.rules import refresh_view
from cardy.interpreter.runtime import RuleInterpreter

CONFIG = GameConfig.from_json_file(
    Path(__file__).resolve().parents[2] / "configs" / "taki.json"
)


def card(value: str, color: str | None = None, n: int = 0) -> Card:
    attributes = {"value": value, "color": color or "wild"}
    return Card(f"{color}-{value}-{n}", attributes)


FILLER = card("9", "yellow", 9)


def game(hand, players: int = 3, top: Card = card("5", "red", 9), deck=(FILLER,)):
    """A started game where p1 holds *hand* (plus nothing else) and *top* is up."""
    engine = make_engine(CONFIG)
    state = engine.start_game([(f"p{i}", f"n{i}") for i in range(1, players + 1)])
    first = replace(state.players[0], hand=Hand(tuple(hand)))
    arranged = replace(
        state,
        players=(first, *state.players[1:]),
        table=Table((top,)),
        deck=Deck(tuple(deck)),
    )
    engine._state = refresh_view(arranged, RuleInterpreter(CONFIG))
    return engine


def fields(state) -> dict:
    return {f["key"]: f["value"] for f in state.public_state["fields"]}


def play(engine, player: str, played: Card):
    return engine.handle_action(
        GameAction(player, "play", {"card_ids": [played.card_id]})
    ).state


def act(engine, player: str, action: str, **payload):
    return engine.handle_action(GameAction(player, action, payload)).state


def choose(engine, player: str, color: str):
    return act(engine, player, "choose", choice_id="choose_color", value=color)


def test_deck_and_settings() -> None:
    assert (CONFIG.deck_size, CONFIG.initial_hand_size) == (92, 8)
    assert (CONFIG.min_players, CONFIG.max_players) == (2, 4)
    counts = Counter((c.get("color"), c["value"]) for c in CONFIG.deck)
    assert len(CONFIG.deck) == 92
    assert counts.pop(("wild", "change_color")) == 4
    assert set(counts.values()) == {2} and len(counts) == 44
    assert "2" not in {value for _, value in counts}


def test_opening_card_is_a_number() -> None:
    engine = make_engine(CONFIG)
    for _ in range(50):
        state = engine.start_game([("p1", "a"), ("p2", "b")])
        assert state.table.top_card.attribute("value").isdigit()
        assert [len(p.hand) for p in state.players] == [8, 8]
        assert fields(state)["active_color"] == state.table.top_card.attribute("color")


@pytest.mark.parametrize(
    "played", [card("7", "red"), card("5", "blue"), card("change_color")]
)
def test_matching_color_value_or_wild(played: Card) -> None:
    state = play(game([played, FILLER]), "p1", played)
    assert state.table.top_card == played


def test_card_that_does_not_match_is_rejected() -> None:
    blue = card("7", "blue")
    with pytest.raises(InvalidCardError):
        play(game([blue, FILLER]), "p1", blue)


@pytest.mark.parametrize(
    "value,players,next_player,direction",
    [
        ("stop", 2, "p1", 1),
        ("stop", 3, "p3", 1),
        ("stop", 4, "p3", 1),
        ("reverse", 2, "p1", -1),
        ("reverse", 3, "p3", -1),
        ("reverse", 4, "p4", -1),
        ("plus", 3, "p1", 1),
        ("7", 3, "p2", 1),
    ],
)
def test_turn_after_a_card(value, players, next_player, direction) -> None:
    played = card(value, "red")
    state = play(game([played, FILLER], players), "p1", played)
    assert state.active_player_id == next_player
    assert state.turn_direction == direction


def test_change_color_choice_sets_the_color_until_the_next_play() -> None:
    wild = card("change_color")
    engine = game([wild, FILLER], 2)
    state = play(engine, "p1", wild)
    assert state.pending_choice.player_id == state.active_player_id == "p1"
    assert [o.value for o in state.pending_choice.options] == [
        "red", "blue", "green", "yellow",
    ]
    with pytest.raises(InvalidActionError):
        choose(engine, "p1", "pink")
    state = choose(engine, "p1", "blue")
    assert state.active_player_id == "p2"
    assert fields(state)["active_color"] == "blue"

    red, blue = card("7", "red"), card("7", "blue")
    second = replace(state.players[1], hand=Hand((red, blue, FILLER)))
    engine._state = replace(state, players=(state.players[0], second))
    with pytest.raises(InvalidCardError):
        play(engine, "p2", red)
    state = play(engine, "p2", blue)
    assert state.vars["active_color"] is None
    assert fields(state)["active_color"] == "blue"


def test_draw_takes_one_card_and_ends_the_turn_even_with_a_playable_card() -> None:
    engine = game([card("7", "red")])
    state = act(engine, "p1", "draw")
    assert len(state.players[0].hand) == 2
    assert state.active_player_id == "p2"


def test_draw_from_an_empty_pile_recycles_all_but_the_top_card() -> None:
    top, under = card("5", "red"), card("3", "blue")
    engine = game([FILLER], deck=())
    engine._state = replace(engine.get_state(), table=Table((under, top)))
    state = act(engine, "p1", "draw")
    assert state.table.cards == (top,)
    assert state.players[0].hand.cards == (FILLER, under)


def test_pass_only_when_no_card_can_be_drawn() -> None:
    engine = game([FILLER])
    with pytest.raises(InvalidActionError):
        act(engine, "p1", "pass")
    engine = game([FILLER], deck=())
    assert [a.action_type for a in engine.get_state().available_actions] == ["pass"]
    with pytest.raises(InvalidActionError):
        act(engine, "p1", "draw")
    assert act(engine, "p1", "pass").active_player_id == "p2"


@pytest.mark.parametrize("value", ["7", "stop", "reverse", "plus", "change_color"])
def test_last_card_wins_at_once(value: str) -> None:
    played = card(value, None if value == "change_color" else "red")
    state = play(game([played]), "p1", played)
    assert state.phase is GamePhase.FINISHED
    assert state.winner_id == "p1"
    assert state.pending_choice is None


def test_chooser_leaving_lets_any_card_be_played() -> None:
    wild = card("change_color")
    engine = game([wild, FILLER], 3)
    play(engine, "p1", wild)
    state = engine.remove_player("p1").state
    assert state.pending_choice is None
    assert state.vars["active_color"] is None
    assert state.active_player_id == "p2"
    hand = state.players[0].hand.cards
    assert state.available_actions[0].playable_card_ids == tuple(
        c.card_id for c in hand
    )


def test_other_player_leaving_keeps_the_choice_open() -> None:
    wild = card("change_color")
    engine = game([wild, FILLER], 3)
    play(engine, "p1", wild)
    state = engine.remove_player("p2").state
    assert state.pending_choice.player_id == "p1"
    assert choose(engine, "p1", "green").active_player_id == "p3"


def test_chooser_leaving_a_two_player_game_ends_it() -> None:
    wild = card("change_color")
    engine = game([wild, FILLER], 2)
    play(engine, "p1", wild)
    result = engine.remove_player("p1")
    assert result.winner_id == "p2"
    assert result.reason == "insufficient_players"
