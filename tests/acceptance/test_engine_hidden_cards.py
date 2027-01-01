"""Hidden cards stay hidden (#133 ``last_action``, #134 error texts).

Every test runs the real path: a JSON config file, ``make_engine``, a local
server and two clients. The checks read only what a player receives. Every
rank and suit in the deck is unique, so any hit is a real leak.

The tested action is always called ``play``; each test gives it other rules.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager

import pytest

from cardy.engine.adapter import make_engine
from cardy.networking import CardyClient
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType
from cardy.ui.start_screen import host_game, join_game

TIMEOUT = 5.0
DECK = [{"rank": f"rk{i:02d}qz", "suit": f"st{i:02d}qz"} for i in range(1, 13)]
DECK_VALUES = [value for card in DECK for value in card.values()]
SECRET = "vaultqz9431"
PIN = 924173


def _do(do, **args):
    return {"do": do, **args}


def _next(client, wanted):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is None:
            continue
        if msg.type is wanted:
            return msg.payload
        if msg.type is MessageType.ERROR:
            raise AssertionError(f"expected {wanted}, got ERROR {msg.payload}")
    raise AssertionError(f"expected {wanted} for {client.username}, got nothing")


@contextmanager
def _game(tmp_path, effects, *, guards=(), cards=1):
    """Yield (actor, other, actor's hand, other's hand) just after the deal."""
    play = {"min_cards": cards, "max_cards": cards, "validate": list(guards), "effects": effects}
    play["past_tense"] = "played"
    config = {
        "game_name": "hidden-cards",
        "deck_size": len(DECK),
        "initial_hand_size": 3,
        "min_players": 2,
        "max_players": 2,
        "shuffle_seed": 7,
        "deck": DECK,
        "rules": {
            "initial_vars": {"secret": SECRET, "pin": PIN, "stash": None},
            "actions": {"play": play},
        },
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    host = host_game(
        path,
        "Hana",
        engine_factory=make_engine,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
        socket_timeout=0.05,
    )
    clients = [host.client]
    try:
        clients.append(join_game(host.host, host.port, "Omar").client)
        for client in clients:
            while len(_next(client, MessageType.LOBBY_UPDATE)["players"]) != 2:
                pass
        clients[0].send_start_game()
        states = [_next(c, MessageType.STATE_UPDATE) for c in clients]
        first = 0 if states[0]["active_player_id"] == clients[0].player_id else 1
        yield (
            clients[first],
            clients[1 - first],
            states[first]["you"]["hand"],
            states[1 - first]["you"]["hand"],
        )
    finally:
        for client in clients:
            client.close()
        if host.server is not None:
            host.server.stop()


def _attributes(card):
    source = card.get("attributes", card)
    return [source["rank"], source["suit"]]


# --- #134: error texts ------------------------------------------------------


def _assert_clean(error, typed_ids, hands):
    text = json.dumps(error)
    leaked = [v for v in (*DECK_VALUES, SECRET, str(PIN)) if v in text]
    hidden_ids = [c["card_id"] for hand in hands for c in hand if c["card_id"] not in typed_ids]
    leaked += [i for i in hidden_ids if i in text]
    leaked += [i for i in re.findall(r"card-\d+", text) if i not in typed_ids]
    assert not leaked, f"error text must hold no hidden card or var value; {leaked} in {text}"


def _set_turn(player):
    return [_do("set_turn", player=player)]


BROKEN_EFFECTS = {
    "whole-other-player-as-set_turn-player": _set_turn("last(players)"),
    "whole-acting-player-as-tag-player": [
        _do("add_player_tag", player="player ?? null", tag="out")
    ],
    "whole-player-as-move_cards-player": [_do("move_cards", player="last(players)")],
    "card-as-set_turn-player": _set_turn("first(hand)"),
    "private-var-as-set_turn-player": _set_turn("vars.secret"),
    "private-var-as-tag-player": [
        _do("remove_player_tag", player="vars.secret", tag="out")
    ],
    "private-var-as-move_cards-player": [_do("move_cards", player="vars.secret")],
    "var-holding-a-hand-value-as-player": [
        _do("set_var", name="stash", value="first(hand).rank"),
        *_set_turn("vars.stash"),
    ],
    "whole-player-as-var-value": [_do("set_var", name="stash", value="last(players)")],
    "card-as-var-value": [_do("set_var", name="stash", value="first(hand)")],
    "hand-cards-not-in-the-table": [
        _do("move_cards", cards="hand", **{"from": "table"}, to="deck")
    ],
    "hand-cards-not-in-the-draw-pile": [
        _do("move_cards", cards="hand", **{"from": "deck"}, to="table")
    ],
    "private-var-as-if-condition": [{"if": "vars.secret ?? false", "then": []}],
}

BROKEN_GUARDS = {
    "private-var-compared-as-number": "vars.secret < 1",
    "private-var-counted-as-list": "count(vars.secret) == 0",
    "private-number-as-attribute-name": "all_equal(cards, vars.pin)",
    "card-as-guard-result": "first(hand) ?? false",
    "hand-as-guard-result": "hand ?? false",
    "whole-player-as-player-id": "player_name(last(players)) == null",
    "whole-player-counted-as-list": "count(first(players)) == 0",
    "unknown-field-of-other-player": "last(players).hand == null",
}


def _check_rule_error(tmp_path, effects, guards=()):
    with _game(tmp_path, effects, guards=guards) as (actor, _, hand, other_hand):
        typed = [hand[0]["card_id"]]
        actor.send_action("play", {"card_ids": typed})
        error = _next(actor, MessageType.ERROR)
        assert error["code"] == "RULE_ERROR", f"a broken rule must give RULE_ERROR: {error}"
        _assert_clean(error, typed, (hand, other_hand))


@pytest.mark.parametrize("effects", BROKEN_EFFECTS.values(), ids=BROKEN_EFFECTS)
def test_error_from_a_broken_effect_shows_no_hidden_value(tmp_path, effects):
    _check_rule_error(tmp_path, effects)


@pytest.mark.parametrize("check", BROKEN_GUARDS.values(), ids=BROKEN_GUARDS)
def test_error_from_a_broken_guard_shows_no_hidden_value(tmp_path, check):
    _check_rule_error(tmp_path, [_do("move_cards")], [{"when": check, "error_message": "no"}])


def test_error_for_naming_another_players_card_does_not_describe_it(tmp_path):
    with _game(tmp_path, [_do("move_cards")]) as (actor, _, hand, other_hand):
        typed = [other_hand[0]["card_id"]]
        actor.send_action("play", {"card_ids": typed})
        error = _next(actor, MessageType.ERROR)
        assert error["code"] == "INVALID_CARD", error
        _assert_clean(error, typed, (hand, other_hand))


# --- #133: last_action ------------------------------------------------------


def _play(actor, other, cards):
    actor.send_action("play", {"card_ids": [c["card_id"] for c in cards]})
    mine = _next(actor, MessageType.STATE_UPDATE)
    theirs = _next(other, MessageType.STATE_UPDATE)
    last = theirs["last_action"]
    assert last is not None, "the other player must receive a last_action"
    assert (last["player_id"], last["action_type"]) == (actor.player_id, "play")
    return mine, theirs


def _ids(cards):
    return [c["card_id"] for c in cards]


def _assert_shown(theirs, card):
    shown = {c["card_id"]: c for c in theirs["last_action"]["cards"]}
    assert card["card_id"] in shown, f"face-up card must be in last_action: {theirs['last_action']}"
    assert _attributes(shown[card["card_id"]]) == _attributes(card)


def _assert_absent(theirs, card):
    text = json.dumps(theirs)
    leaked = [v for v in (card["card_id"], *_attributes(card)) if v in text]
    assert not leaked, (
        f"a card that is not face up after the action must not reach others; {leaked} in "
        f"last_action={theirs['last_action']}"
    )


def test_card_played_face_up_is_shown_in_last_action(tmp_path):
    with _game(tmp_path, [_do("move_cards")]) as (actor, other, hand, _):
        mine, theirs = _play(actor, other, hand[:1])
        assert _ids(mine["table"]["cards"]) == _ids(hand[:1])
        _assert_shown(theirs, hand[0])


NOT_PUBLIC = {
    "card-stays-in-hand": [],
    "card-put-in-draw-pile": [_do("move_cards", to="deck")],
    "card-goes-to-table-then-back-to-hand": [
        _do("move_cards"),
        _do("move_cards", **{"from": "table"}, to="hand"),
    ],
    "card-goes-to-table-then-into-draw-pile": [
        _do("move_cards"),
        _do("move_cards", **{"from": "table"}, to="deck"),
    ],
}


@pytest.mark.parametrize("effects", NOT_PUBLIC.values(), ids=NOT_PUBLIC)
def test_card_not_face_up_after_the_action_never_reaches_others(tmp_path, effects):
    with _game(tmp_path, effects) as (actor, other, hand, _):
        mine, theirs = _play(actor, other, hand[:1])
        assert mine["table"]["cards"] == [], "precondition: nothing is left face up"
        _assert_absent(theirs, hand[0])


def test_only_the_face_up_card_of_two_is_shown(tmp_path):
    effects = [
        _do("move_cards"),
        _do("move_cards", cards="without(cards, card)", **{"from": "table"}, to="deck"),
    ]
    with _game(tmp_path, effects, cards=2) as (actor, other, hand, _):
        mine, theirs = _play(actor, other, hand[:2])
        assert _ids(mine["table"]["cards"]) == _ids(hand[:1])
        _assert_shown(theirs, hand[0])
        _assert_absent(theirs, hand[1])
