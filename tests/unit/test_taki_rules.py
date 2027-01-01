"""Acceptance tests for the Taki rules (#145, #146), played through the engine.

Every test uses the real ``configs/taki.json``. Exact situations are built with
``make_state`` from the cards of a real deal and then run through
``cardy.engine.rules``.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import (
    EngineError,
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
)
from cardy.engine import rules
from cardy.engine.adapter import make_engine
from cardy.engine.model import make_state

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "configs" / "taki.json"

COLORS = ("red", "blue", "green", "yellow")
NUMBERS = ("1", "3", "4", "5", "6", "7", "8", "9")
VALUES = NUMBERS + ("stop", "reverse", "plus")
HEX = {"red": "#99221e", "blue": "#234f7a", "green": "#28613b", "yellow": "#9e7418"}
WILD = "wild"


AGREED_DECK = r"""
{ "groups":[
    { "cartesian":{ "color":["red","blue","green","yellow"], "value":["1","3","4","5","6","7","8","9","stop","reverse","plus"] }, "copies":2 },
    { "cards":[{ "color":"wild", "value":"change_color" }], "copies":4 } ] }
"""

AGREED_RULES = r"""
{
  "initial_vars":{ "active_color":null },
  "setup":{ "effects":[{ "do":"deal_to_pile","to":"table","count":1,"where":"card.color != 'wild' and card.value not in ['stop','reverse','plus']","reshuffle_rejected":true }] },
  "actions": {
    "play":{ "kind":"card_selection", "style":"primary", "min_cards":1, "max_cards":1, "past_tense":"played",
      "validate":[{"when":"top_card == null or card.color == 'wild' or (vars.active_color != null and card.color == vars.active_color) or (vars.active_color == null and (top_card.color == 'wild' or card.color == top_card.color or card.value == top_card.value))", "error_type":"invalid_card", "error_message":"Must match active color, top card, or be wild."}],
      "effects":[{"do":"move_cards","to":"table"},{"do":"set_var","name":"active_color","value":"null"},
        {"do":"skip_turns","count":1,"if":"card.value == 'stop'"},
        {"if":"card.value == 'reverse'","then":[{"do":"reverse_direction"},{"do":"repeat_turn","if":"player_count == 2"}]},
        {"do":"repeat_turn","if":"card.value == 'plus'"},
        {"do":"request_choice","choice_id":"choose_color","if":"card.value == 'change_color'"}] },
    "draw":{ "kind":"simple", "label":"Draw Card", "style":"secondary", "past_tense":"drew a card",
      "validate":[{"when":"deck_count > 0 or table_count > 1","error_type":"invalid_action","error_message":"No cards left."}],
      "effects":[{"do":"draw_cards","player":"player.id","count":1,"auto_recycle":true,"keep_top":1}] },
    "pass":{ "kind":"simple", "label":"Pass (Empty Draw Pile)", "counts_as_turn":false, "past_tense":"passed",
      "validate":[{"when":"deck_count == 0 and table_count <= 1","error_type":"invalid_action","error_message":"Draw pile not empty."}], "effects":[] }
  },
  "choices":{ "choose_color":{ "prompt":"Choose the active color", "options":["red","blue","green","yellow"],
    "on_resolve":[{"do":"set_var","name":"active_color","value":"choice"}], "on_cancel":[{"do":"set_var","name":"active_color","value":"null"}] }},
  "public_state_view":[{ "key":"active_color", "label":"Active Color", "value":"vars.active_color ?? top_card.color" }]
}
"""


# --- helpers -----------------------------------------------------------------


@pytest.fixture(scope="module")
def config():
    assert CONFIG_PATH.is_file(), "expected the Taki game file configs/taki.json (#145)"
    return GameConfig.from_json_file(CONFIG_PATH)


@pytest.fixture(scope="module")
def raw():
    assert CONFIG_PATH.is_file(), "expected the Taki game file configs/taki.json (#145)"
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def seats(n):
    return [(f"p{i}", f"User{i}") for i in range(1, n + 1)]


def started(config, n=2, seed=1):
    engine = make_engine(replace(config, shuffle_seed=seed))
    engine.start_game(seats(n))
    return engine


def every_card(state):
    cards = list(state.deck.cards) + list(state.table.cards)
    for player in state.players:
        cards += player.hand.cards
    return cards


def fields(state):
    return {f["key"]: f["value"] for f in state.public_state["fields"]}


def kind(card):
    if card.attribute("value") == "change_color":
        return WILD
    return f"{card.attribute('color')} {card.attribute('value')}"


@pytest.fixture
def build(config):
    """Build a PLAYING state. Cards are named like "red 5", "blue stop", "wild".

    The last card of ``table`` is on top. ``deck=None`` puts all unused cards in
    the draw pile, and its first card is the next one drawn.
    """
    pool = every_card(started(config).get_state())

    def _build(hands, table=("red 5",), deck=None, active="p1", direction=1,
               color=None):
        free = list(pool)

        def take(name):
            for card in free:
                if kind(card) == name:
                    free.remove(card)
                    return card
            raise AssertionError(f"expected another '{name}' card in the 92-card deck")

        taken_hands = [[take(n) for n in hand] for hand in hands]
        taken_table = [take(n) for n in table]
        taken_deck = list(free) if deck is None else [take(n) for n in deck]
        return make_state(
            config=config,
            players=[(pid, name, hand) for (pid, name), hand
                     in zip(seats(len(hands)), taken_hands)],
            table=taken_table,
            deck=taken_deck,
            active_player_id=active,
            turn_direction=direction,
            vars={"active_color": color},
        )

    return _build


def hand(state, pid):
    return next(p.hand.cards for p in state.players if p.player_id == pid)


def card_id(state, pid, name):
    return next(c.card_id for c in hand(state, pid) if kind(c) == name)


def act(state, action_type, payload=None, pid=None, rng=None):
    pid = pid or state.active_player_id
    return rules.handle_action(
        state, GameAction(pid, action_type, payload or {}), rng=rng or random.Random(0)
    )


def play(state, name, pid=None):
    pid = pid or state.active_player_id
    return act(state, "play", {"card_ids": [card_id(state, pid, name)]}, pid=pid)


def choose(state, value, pid=None):
    return act(state, "choose", {"choice_id": "choose_color", "value": value}, pid=pid)


def offered(state):
    return {a.action_type: a for a in state.available_actions}


def playable(state):
    play_action = offered(state).get("play")
    ids = set(play_action.playable_card_ids) if play_action else set()
    return sorted(kind(c) for c in hand(state, state.active_player_id) if c.card_id in ids)


FILLER = ["blue 1", "green 3", "yellow 4"]


# One hand per other seat, so no card is needed more than twice.
OTHERS = [FILLER, ["blue 6", "green 7", "yellow 8"], ["blue 9", "green 4", "yellow 5"]]


def table_of(n, first):
    return [first] + [list(h) for h in OTHERS[: n - 1]]


# --- #145: the game file -----------------------------------------------------


def test_taki_file_loads_with_the_required_settings(config):
    make_engine(config)
    assert (config.game_name, config.deck_size, config.initial_hand_size) == ("taki", 92, 8)
    assert (config.min_players, config.max_players) == (2, 4)
    assert (config.end_condition, config.max_turns, config.shuffle_seed) == (
        "empty_hand", None, None)


def test_deck_is_92_cards_two_of_each_color_value_and_four_wilds(config):
    cards = every_card(started(config).get_state())
    expected = Counter({f"{c} {v}": 2 for c in COLORS for v in VALUES})
    expected[WILD] = 4
    assert len(cards) == 92
    assert len({c.card_id for c in cards}) == 92
    assert Counter(kind(c) for c in cards) == expected
    for c in cards:
        if kind(c) == WILD:
            assert dict(c.attributes) == {"color": "wild", "value": "change_color"}


def test_card_display_has_the_required_slots_and_colors(raw):
    special = ("stop", "reverse", "plus", "change_color")

    def by_value(*shown):
        return {"value": dict(zip(special, shown))}

    display = raw["card_display"]
    assert display["corner_template"] == "{value}"
    assert display["center_template"] == "{value}"
    assert display["short_template"] == "{color}:{value}"
    assert display["label_template"] == "{color} {value}"
    assert display["display_maps"] == by_value("STOP", "REV", "+", "WILD")
    assert display["center_maps"] == by_value("⊘", "⇄", "+", "★")
    assert display["badge_map"] == by_value("SKIP", "DIR", "+TURN", "COLOR")
    assert display["symbol_maps"] == {
        "color": {"red": "R", "blue": "B", "green": "G", "yellow": "Y", "wild": "W"},
        **by_value("STOP", "REV", "+", "WILD"),
    }
    assert display["accent_attr"] == "color"
    assert display["accent_colors"] == {**HEX, "wild": "#5c3b6e"}


def test_color_choice_offers_the_four_colors(raw):
    assert raw["rules"]["choices"]["choose_color"]["options"] == list(COLORS)


def test_deck_and_rules_are_the_agreed_ones(raw):
    assert raw["deck"] == json.loads(AGREED_DECK)
    assert raw["rules"] == json.loads(AGREED_RULES)


def test_no_python_source_file_names_the_game():
    named = [str(p.relative_to(ROOT)) for p in (ROOT / "src").rglob("*.py")
             if re.search("taki", p.read_text(encoding="utf-8"), re.IGNORECASE)]
    assert named == [], "the game must be pure JSON (#145)"


# --- deal and opening card ---------------------------------------------------


@pytest.mark.parametrize("n", [2, 3, 4])
def test_deal_gives_8_cards_each_one_opening_card_and_the_rest_to_draw(config, n):
    state = started(config, n).get_state()
    assert [len(p.hand.cards) for p in state.players] == [8] * n
    assert len(state.table.cards) == 1
    assert len(state.deck.cards) == 92 - 8 * n - 1
    assert len({c.card_id for c in every_card(state)}) == 92
    assert state.phase is GamePhase.PLAYING
    assert state.active_player_id == "p1"
    assert state.turn_direction == 1
    assert state.pending_choice is None
    assert state.public_state["draw_pile_count"] == 92 - 8 * n - 1
    assert state.public_state["turn_direction"] == 1
    assert fields(state) == {"active_color": state.table.cards[-1].attribute("color")}
    assert "draw" in offered(state)
    assert "pass" not in offered(state)


def test_opening_card_is_always_a_number_card(config):
    for seed in range(50):
        top = started(config, 4, seed).get_state().table.cards[-1]
        assert top.attribute("value") in NUMBERS, f"seed {seed} opened on {kind(top)}"
        assert top.attribute("color") in COLORS


def test_same_seed_gives_the_same_deal(config):
    first, second = (started(config, 3, 7).get_state() for _ in range(2))
    assert every_card(first) == every_card(second)


@pytest.mark.parametrize("n", [1, 5])
def test_game_needs_2_to_4_players(config, n):
    engine = make_engine(config)
    with pytest.raises(EngineError):
        engine.start_game(seats(n))


# --- matching ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["red 9", "blue 5", "wild"])
def test_play_matching_color_value_or_wild_moves_card_to_top(build, name):
    state = build([[name, "green 1"], FILLER])
    after = play(state, name)
    assert kind(after.table.cards[-1]) == name
    assert [kind(c) for c in hand(after, "p1")] == ["green 1"]


def test_card_matching_neither_color_nor_value_is_rejected(build):
    state = build([["blue 9", "red 1"], FILLER])
    with pytest.raises(InvalidCardError):
        play(state, "blue 9")
    assert len(state.table.cards) == 1


def test_available_play_lists_exactly_the_matching_cards(build):
    # p1 draws first, so that the engine publishes p2's actions.
    after = act(build([["red 1"], ["red 9", "blue 5", "wild", "green 1"]]), "draw")
    assert set(offered(after)) == {"play", "draw"}
    assert playable(after) == ["blue 5", "red 9", "wild"]


def test_rejected_card_through_the_adapter_leaves_the_game_unchanged(config):
    engine = started(config, 2)
    state = engine.get_state()
    top = state.table.cards[-1]
    bad = next(
        c for c in hand(state, "p1")
        if kind(c) != WILD and c.attribute("color") != top.attribute("color")
        and c.attribute("value") != top.attribute("value")
    )
    with pytest.raises(InvalidCardError):
        engine.handle_action(GameAction("p1", "play", {"card_ids": [bad.card_id]}))
    assert engine.get_state() is state


def test_playing_out_of_turn_is_rejected(build):
    state = build([["red 1"], ["red 3"]])
    with pytest.raises(OutOfTurnError):
        play(state, "red 3", pid="p2")


def test_playing_a_card_not_in_hand_is_rejected(build):
    state = build([["red 1"], ["red 3"]])
    with pytest.raises(InvalidCardError):
        act(state, "play", {"card_ids": [hand(state, "p2")[0].card_id]})


@pytest.mark.parametrize("name", ["blue 3", "wild"])
def test_chosen_color_allows_that_color_or_a_wild(build, name):
    state = build([[name, "red 1"], FILLER], color="blue")
    after = play(state, name)
    assert kind(after.table.cards[-1]) == name
    assert after.vars["active_color"] is None, "a new play resets the chosen color"


def test_chosen_color_refuses_a_card_matching_only_by_value(build):
    state = build([["green 5", "red 1"], FILLER], color="blue")
    with pytest.raises(InvalidCardError):
        play(state, "green 5")


def test_chosen_color_overrides_the_color_of_the_top_card(build):
    state = build([["red 3", "blue 1"], FILLER], color="blue")
    with pytest.raises(InvalidCardError):
        play(state, "red 3")


def test_after_a_wild_only_the_chosen_color_or_another_wild_matches(build):
    state = build([["wild", "red 1"], ["green 3", "red 3", "wild"]])
    after = choose(play(state, "wild"), "green")
    assert fields(after)["active_color"] == "green"
    assert playable(after) == ["green 3", "wild"]
    with pytest.raises(InvalidCardError):
        play(after, "red 3")
    later = play(after, "green 3")
    assert later.vars["active_color"] is None
    assert fields(later)["active_color"] == "green"


# --- drawing -----------------------------------------------------------------


def test_draw_takes_the_next_card_and_ends_the_turn_even_with_a_playable_card(build):
    state = build([["red 1"], FILLER, FILLER], deck=["yellow 9", "yellow 8"])
    after = act(state, "draw")
    assert [kind(c) for c in hand(after, "p1")] == ["red 1", "yellow 9"]
    assert [kind(c) for c in after.deck.cards] == ["yellow 8"]
    assert after.table.cards == state.table.cards
    assert after.active_player_id == "p2"
    assert after.turn_number == state.turn_number + 1
    assert after.public_state["draw_pile_count"] == 1


def test_draw_follows_the_reversed_direction(build):
    state = build([["red 1"], FILLER, FILLER], direction=-1)
    assert act(state, "draw").active_player_id == "p3"


def test_draw_takes_no_card_ids(build):
    state = build([["red 1"], FILLER])
    with pytest.raises(InvalidActionError):
        act(state, "draw", {"card_ids": [hand(state, "p1")[0].card_id]})


# --- Stop, Change Direction, Plus --------------------------------------------


@pytest.mark.parametrize("n,direction,expected", [
    (2, 1, "p1"), (2, -1, "p1"), (3, 1, "p3"), (3, -1, "p2"), (4, 1, "p3"), (4, -1, "p3"),
])
def test_stop_skips_the_next_player(build, n, direction, expected):
    state = build(table_of(n, ["red stop", "red 1"]), direction=direction)
    after = play(state, "red stop")
    assert after.active_player_id == expected
    assert after.turn_direction == direction


@pytest.mark.parametrize("n,direction,expected", [
    (2, 1, "p1"), (2, -1, "p1"), (3, 1, "p3"), (3, -1, "p2"), (4, 1, "p4"), (4, -1, "p2"),
])
def test_change_direction_reverses_and_with_2_players_repeats(build, n, direction, expected):
    state = build(table_of(n, ["red reverse", "red 1"]), direction=direction)
    after = play(state, "red reverse")
    assert after.turn_direction == -direction
    assert after.public_state["turn_direction"] == -direction
    assert after.active_player_id == expected


def test_reversed_direction_stays_and_a_second_reverse_restores_it(build):
    state = build([["red reverse", "red 1", "red 9"], ["red 3", "red 4"],
                   ["red 6", "red 7"], ["red reverse", "red 8"]])
    after = play(state, "red reverse")
    after = play(after, "red reverse", pid="p4")
    assert (after.turn_direction, after.active_player_id) == (1, "p1")
    after = play(after, "red 1")
    assert after.active_player_id == "p2"


@pytest.mark.parametrize("n", [2, 3, 4])
def test_plus_gives_the_same_player_another_turn(build, n):
    state = build(table_of(n, ["red plus", "red 1", "red 3"]))
    after = play(state, "red plus")
    assert after.active_player_id == "p1"
    assert play(after, "red 1").active_player_id == "p2"


def test_player_may_draw_on_the_extra_turn_which_ends_it(build):
    after = play(build([["red plus", "red 1"], FILLER]), "red plus")
    assert act(after, "draw").active_player_id == "p2"


# --- Change Color ------------------------------------------------------------


def test_change_color_opens_a_choice_for_the_player_who_played_it(build):
    state = build([["wild", "red 1"], FILLER, FILLER])
    after = play(state, "wild")
    choice = after.pending_choice
    assert choice is not None, "expected a color choice after Change Color"
    assert (choice.choice_id, choice.player_id) == ("choose_color", "p1")
    assert {o.value: o.accent_hex for o in choice.options} == HEX
    assert [o.label for o in choice.options] == list(COLORS)
    assert after.active_player_id == "p1"
    assert tuple(after.available_actions) == ()


@pytest.mark.parametrize("color", COLORS)
@pytest.mark.parametrize("direction,expected", [(1, "p2"), (-1, "p3")])
def test_choosing_a_color_sets_it_and_passes_the_turn(build, color, direction, expected):
    state = build([["wild", "red 1"], FILLER, FILLER], direction=direction)
    opened = play(state, "wild")
    after = choose(opened, color)
    assert after.pending_choice is None
    assert after.vars["active_color"] == color
    assert fields(after)["active_color"] == color
    assert after.active_player_id == expected
    assert after.turn_number == opened.turn_number == state.turn_number + 1


def test_change_color_can_be_played_on_any_card(build):
    state = build([["wild", "red 1"], FILLER], table=["yellow stop"])
    assert play(state, "wild").pending_choice is not None


@pytest.mark.parametrize("payload", [
    {"choice_id": "choose_color", "value": "purple"},
    {"choice_id": "other", "value": "red"},
    {"choice_id": "choose_color"},
    {"choice_id": "choose_color", "value": "red", "extra": 1},
])
def test_bad_color_answer_is_rejected_and_the_choice_stays_open(build, payload):
    opened = play(build([["wild", "red 1"], FILLER]), "wild")
    with pytest.raises(InvalidActionError):
        act(opened, "choose", payload)
    assert opened.pending_choice is not None
    assert choose(opened, "red").vars["active_color"] == "red"


@pytest.mark.parametrize("action", ["draw", "play", "pass"])
def test_other_actions_are_rejected_while_a_color_is_being_chosen(build, action):
    opened = play(build([["wild", "red 1"], FILLER]), "wild")
    payload = {"card_ids": [hand(opened, "p1")[0].card_id]} if action == "play" else {}
    with pytest.raises(InvalidActionError):
        act(opened, action, payload)


def test_only_the_chooser_may_choose_the_color(build):
    opened = play(build([["wild", "red 1"], FILLER]), "wild")
    with pytest.raises(OutOfTurnError):
        choose(opened, "red", pid="p2")


def test_choosing_without_an_open_choice_is_rejected(build):
    with pytest.raises(InvalidActionError):
        choose(build([["red 1"], FILLER]), "red")


# --- draw pile runs out ------------------------------------------------------


UNDER = ["blue 1", "blue 3", "blue 4", "blue 6", "blue 7", "red 5"]


def test_draw_from_empty_pile_refills_it_from_the_table_except_the_top(build):
    state = build([["red 1"], FILLER], table=UNDER, deck=[])
    after = act(state, "draw")
    assert after.table.cards == state.table.cards[-1:], "only the top card stays"
    drawn = hand(after, "p1")[-1]
    assert len(hand(after, "p1")) == 2
    assert sorted(c.card_id for c in (drawn, *after.deck.cards)) == sorted(
        c.card_id for c in state.table.cards[:-1])
    assert after.public_state["draw_pile_count"] == 4
    assert after.active_player_id == "p2"


def test_refill_is_the_same_for_the_same_random_seed(build):
    state = build([["red 1"], FILLER], table=UNDER, deck=[])
    first = act(state, "draw", rng=random.Random(3))
    second = act(state, "draw", rng=random.Random(3))
    assert first.deck.cards == second.deck.cards
    assert hand(first, "p1") == hand(second, "p1")


def test_drawing_the_last_card_does_not_refill_yet(build):
    state = build([["red 1"], FILLER], table=UNDER, deck=["yellow 9"])
    after = act(state, "draw")
    assert after.deck.cards == ()
    assert after.table.cards == state.table.cards


@pytest.mark.parametrize("table,deck,can_draw", [
    (["red 5"], [], False),
    (["red 3", "red 5"], [], True),
    (["red 5"], ["yellow 9"], True),
])
def test_pass_is_offered_only_when_nothing_can_be_drawn(build, table, deck, can_draw):
    # p1 draws or passes first, so that the engine publishes p2's actions.
    state = build([["red 1"], FILLER], table=table, deck=deck)
    legal, illegal = ("draw", "pass") if can_draw else ("pass", "draw")
    with pytest.raises(InvalidActionError):
        act(state, illegal)
    after = act(state, legal)
    assert after.active_player_id == "p2"
    # A pass does not count toward the turn limit.
    assert after.turn_number == state.turn_number + (1 if can_draw else 0)


def test_empty_piles_offer_pass_and_not_draw_to_the_next_player(build):
    after = act(build([["red 1"], FILLER], deck=[]), "pass")
    assert "pass" in offered(after)
    assert "draw" not in offered(after)


# --- winning -----------------------------------------------------------------


@pytest.mark.parametrize("n", [2, 3])
@pytest.mark.parametrize("name", ["red 9", "red stop", "red reverse", "red plus", "wild"])
def test_playing_the_last_card_wins_at_once(build, n, name):
    after = play(build(table_of(n, [name])), name)
    assert after.phase is GamePhase.FINISHED, f"a final {name} must win"
    assert after.winner_id == "p1"
    assert after.end_reason == "empty_hand"
    assert after.active_player_id is None
    assert after.pending_choice is None, "no color choice after the winning card"
    assert tuple(after.available_actions) == ()


# --- a player leaves ---------------------------------------------------------


@pytest.mark.parametrize("n,direction,leaver,expected", [
    (3, 1, "p1", "p2"), (3, 1, "p2", "p3"), (3, 1, "p3", "p1"),
    (3, -1, "p1", "p3"), (3, -1, "p2", "p1"), (3, -1, "p3", "p2"),
    (4, 1, "p2", "p3"), (4, 1, "p4", "p1"), (4, -1, "p1", "p4"), (4, -1, "p3", "p2"),
])
def test_player_leaving_on_own_turn_passes_to_the_next_seat(build, n, direction, leaver, expected):
    hands = table_of(n, ["red 1", "red 3"])
    state = build(hands, active=leaver, direction=direction)
    after = rules.remove_player(state, leaver)
    assert after.phase is GamePhase.PLAYING
    assert after.active_player_id == expected
    assert after.turn_direction == direction
    assert after.turn_number == state.turn_number
    assert "draw" in offered(after)
    assert act(after, "draw").phase is GamePhase.PLAYING


@pytest.mark.parametrize("direction", [1, -1])
def test_another_player_leaving_keeps_the_turn(build, direction):
    state = build(table_of(3, ["red 1"]), direction=direction)
    after = rules.remove_player(state, "p2")
    assert after.active_player_id == "p1"
    assert [p.player_id for p in after.players] == ["p1", "p3"]


def test_player_leaving_a_2_player_game_ends_it(build):
    after = rules.remove_player(build([["red 1"], FILLER]), "p1")
    assert after.phase is GamePhase.FINISHED
    assert after.end_reason == "insufficient_players"


@pytest.mark.parametrize("direction,expected", [(1, "p2"), (-1, "p3")])
def test_chooser_leaving_closes_the_choice_and_any_card_may_follow(build, direction, expected):
    next_hand = ["green 9", "yellow stop", "blue plus", "blue reverse"]
    hands = [["wild", "red 1"], FILLER, FILLER]
    hands[int(expected[1]) - 1] = next_hand
    opened = play(build(hands, direction=direction, color="red"), "wild")
    after = rules.remove_player(opened, "p1")
    assert after.phase is GamePhase.PLAYING
    assert after.pending_choice is None, "the leaver's choice must be closed"
    assert after.vars["active_color"] is None
    assert fields(after)["active_color"] == WILD
    assert after.active_player_id == expected
    assert playable(after) == sorted(next_hand), "the next player must be able to go on"
    assert "draw" in offered(after)
    for name in next_hand:
        assert kind(play(after, name).table.cards[-1]) == name
    assert act(after, "draw").phase is GamePhase.PLAYING


def test_another_player_leaving_during_a_choice_keeps_it_open(build):
    opened = play(build([["wild", "red 1"], FILLER, FILLER]), "wild")
    after = rules.remove_player(opened, "p2")
    assert after.pending_choice is not None
    assert after.pending_choice.player_id == "p1"
    done = choose(after, "blue")
    assert done.vars["active_color"] == "blue"
    assert done.active_player_id == "p3"


def test_chooser_leaving_a_2_player_game_ends_it(build):
    opened = play(build([["wild", "red 1"], FILLER]), "wild")
    after = rules.remove_player(opened, "p1")
    assert after.phase is GamePhase.FINISHED
    assert after.end_reason == "insufficient_players"
    assert after.pending_choice is None


def test_mid_choice_disconnect_through_the_adapter_lets_the_game_go_on(config):
    for seed in range(200):
        engine = started(config, 3, seed)
        wild = [c for c in hand(engine.get_state(), "p1") if kind(c) == WILD]
        if wild:
            break
    else:
        pytest.fail("no seed below 200 dealt the first player a Change Color")
    engine.handle_action(GameAction("p1", "play", {"card_ids": [wild[0].card_id]}))
    assert engine.get_state().pending_choice is not None

    result = engine.remove_player("p1")

    state = result.state
    assert result.game_over is False
    assert result.reason == "player_disconnected"
    assert state.pending_choice is None
    assert state.active_player_id == "p2"
    assert playable(state) == sorted(kind(c) for c in hand(state, "p2"))
    first = hand(state, "p2")[0]
    engine.handle_action(GameAction("p2", "play", {"card_ids": [first.card_id]}))
    assert engine.get_state().table.cards[-1] == first
