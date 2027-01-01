"""The draw pile blocks: ``recycle_pile``, ``draw_cards`` and ``deal_to_pile``."""

import random

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.model import Card, make_state
from cardy.interpreter import EffectError, ExpressionEvalError, RuleInterpreter

CARDS = tuple(Card(f"c{i}", {"v": str(i)}) for i in range(1, 11))


def config(rules):
    return GameConfig(
        deck_size=12, initial_hand_size=2, min_players=2, max_players=4, rules=rules
    )


def setup(deck=(), table=(), hand=()):
    loaded = config({"actions": {"go": {"effects": [], "past_tense": "went"}}})
    state = make_state(
        config=loaded,
        players=[("p1", "Ann", hand), ("p2", "Bo", ())],
        deck=deck,
        table=table,
    )
    return RuleInterpreter(loaded), state


def run(effect, deck=(), table=(), hand=(), seed=7):
    interpreter, state = setup(deck, table, hand)
    result = interpreter.run(
        (effect,), state, names={"player_id": "p1"}, rng=random.Random(seed)
    )
    assert sorted(every(result.state)) == sorted(every(state))
    return result


def every(state):
    piles = [state.deck, state.table, *(p.hand for p in state.players)]
    return [card.card_id for pile in piles for card in pile.cards]


def ids(pile):
    return [card.card_id for card in pile.cards]


def unused(rng, seed=7):
    return rng.getstate() == random.Random(seed).getstate()


def recycle(**args):
    return {"do": "recycle_pile", "from": "table", "to": "deck", **args}


def draw(**args):
    return {"do": "draw_cards", "player": "player.id", **args}


def deal(**args):
    return {"do": "deal_to_pile", "to": "table", **args}


# --- recycle_pile -------------------------------------------------------------


@pytest.mark.parametrize(
    "table, keep_top, deck, left",
    [
        (0, 0, [], []),
        (0, 1, [], []),
        (1, 0, ["c1"], []),
        (1, 1, [], ["c1"]),
        (1, 2, [], ["c1"]),
        (4, 0, ["c1", "c2", "c3", "c4"], []),
        (4, 1, ["c1", "c2", "c3"], ["c4"]),
        (4, 2, ["c1", "c2"], ["c3", "c4"]),
    ],
)
def test_recycle_keeps_the_top_cards(table, keep_top, deck, left):
    result = run(recycle(keep_top=keep_top, shuffle=False), table=CARDS[:table])
    assert ids(result.state.deck) == deck
    assert ids(result.state.table) == left


def test_recycle_goes_behind_the_draw_pile_and_keeps_one_by_default():
    result = run(recycle(shuffle=False), deck=CARDS[4:6], table=CARDS[:3])
    assert ids(result.state.deck) == ["c5", "c6", "c1", "c2"]
    assert ids(result.state.table) == ["c3"]
    assert unused(result.rng)


def test_recycle_shuffles_with_the_rng_the_same_way_each_time():
    expected = ["c1", "c2", "c3", "c4", "c5", "c6", "c7"]
    random.Random(7).shuffle(expected)
    for _ in range(2):
        result = run(recycle(), deck=CARDS[8:9], table=CARDS[:8])
        assert ids(result.state.deck) == ["c9", *expected]
        assert ids(result.state.table) == ["c8"]
        assert not unused(result.rng)


def test_recycle_with_too_few_cards_does_not_use_the_rng():
    assert unused(run(recycle(), table=CARDS[:1]).rng)


# --- draw_cards ---------------------------------------------------------------


def test_draw_takes_from_the_front_to_the_end_of_the_hand():
    result = run(draw(count=2), deck=CARDS[1:4], hand=CARDS[:1])
    assert ids(result.state.players[0].hand) == ["c1", "c2", "c3"]
    assert ids(result.state.deck) == ["c4"]


def test_draw_more_than_the_pile_holds_stops_without_an_error():
    result = run(draw(count=5), deck=CARDS[:2], table=CARDS[2:5])
    assert ids(result.state.players[0].hand) == ["c1", "c2"]
    assert ids(result.state.table) == ["c3", "c4", "c5"]


def test_draw_from_an_empty_pile_without_recycling_draws_nothing():
    result = run(draw(), table=CARDS[:3])
    assert ids(result.state.players[0].hand) == []
    assert ids(result.state.table) == ["c1", "c2", "c3"]


@pytest.mark.parametrize(
    "table, drawn, left", [(0, 0, []), (1, 0, ["c1"]), (3, 1, ["c3"])]
)
def test_draw_from_an_empty_pile_with_recycling(table, drawn, left):
    result = run(draw(auto_recycle=True), table=CARDS[:table])
    assert len(result.state.players[0].hand.cards) == drawn
    assert ids(result.state.table) == left


def test_drawing_the_last_card_does_not_recycle():
    result = run(draw(auto_recycle=True), deck=CARDS[:1], table=CARDS[1:4])
    assert ids(result.state.deck) == []
    assert ids(result.state.table) == ["c2", "c3", "c4"]
    assert unused(result.rng)


def test_draw_recycles_in_the_middle_and_replays_with_the_same_seed():
    effect = draw(count=5, auto_recycle=True, keep_top=2)
    first = run(effect, deck=CARDS[:1], table=CARDS[1:7])
    second = run(effect, deck=CARDS[:1], table=CARDS[1:7])
    assert first.state == second.state
    assert ids(first.state.players[0].hand)[0] == "c1"
    assert len(first.state.players[0].hand.cards) == 5
    assert ids(first.state.table) == ["c6", "c7"]


# --- deal_to_pile -------------------------------------------------------------


def test_deal_first_card_passes_without_a_shuffle():
    result = run(deal(), deck=CARDS[:4])
    assert ids(result.state.table) == ["c1"]
    assert ids(result.state.deck) == ["c2", "c3", "c4"]
    assert unused(result.rng)


def test_deal_shuffles_the_remaining_pile_once_when_a_card_fails():
    expected = ["c1", "c3", "c4", "c5"]
    random.Random(7).shuffle(expected)
    result = run(deal(where="card.v != '1'"), deck=CARDS[:5])
    assert ids(result.state.table) == ["c2"]
    assert ids(result.state.deck) == expected


def test_deal_without_reshuffle_puts_rejected_cards_at_the_back_in_order():
    effect = deal(
        count=2, where="card.v == '3' or card.v == '4'", reshuffle_rejected=False
    )
    result = run(effect, deck=CARDS[:5])
    assert ids(result.state.table) == ["c3", "c4"]
    assert ids(result.state.deck) == ["c5", "c1", "c2"]
    assert unused(result.rng)


@pytest.mark.parametrize(
    "effect", [deal(where=False), deal(count=3), deal(count=0), deal(where="1 ?? 2")]
)
def test_deal_that_cannot_be_done_raises_and_changes_nothing(effect):
    interpreter, state = setup(deck=CARDS[:2])
    rng = random.Random(7)
    with pytest.raises((EffectError, ExpressionEvalError)):
        interpreter.run((effect,), state, rng=rng)
    assert ids(state.deck) == ["c1", "c2"]
    assert unused(rng)


# --- errors and load checks ---------------------------------------------------


@pytest.mark.parametrize(
    "effect",
    [
        draw(player="'zz'"),
        draw(player=None),
        draw(count="table_count"),
        recycle(keep_top="top_card.v"),
    ],
)
def test_bad_values_raise(effect):
    with pytest.raises(EffectError):
        run(effect, deck=CARDS[:1])


@pytest.mark.parametrize(
    "effect",
    [
        draw(count=0),
        draw(keep_top=-1),
        draw(auto_recycle="true"),
        {"do": "draw_cards"},
        {**recycle(), "from": "deck"},
        {"do": "recycle_pile"},
        recycle(shuffle=1),
        {"do": "deal_to_pile"},
        deal(to="deck"),
        deal(count="'a'"),
        deal(where="card.nope == '1'"),
        deal(reshuffle_rejected=None),
    ],
)
def test_faults_are_reported_when_the_rules_load(effect):
    loaded = GameConfig(
        deck=[{"v": "1"}] * 10,
        deck_size=10,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        rules={"actions": {"go": {"effects": [effect], "past_tense": "went"}}},
    )
    with pytest.raises(InvalidConfigError, match=r"rules\.actions\.go\.effects\[0\]"):
        RuleInterpreter(loaded)


def test_the_draw_pile_blocks_are_allowed_in_setup_and_on_removal():
    effects = [deal(where="card.v == '1'"), recycle()]
    RuleInterpreter(
        config(
            {
                "actions": {"go": {"effects": [], "past_tense": "went"}},
                "setup": {"effects": [deal()]},
                "triggers": {"on_player_removed": effects[1:]},
            }
        )
    )
