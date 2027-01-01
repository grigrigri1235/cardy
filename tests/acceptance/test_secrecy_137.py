"""#137 secrecy: no message ever carries another player's cards or the draw pile.

Every check reads the raw bytes each player's socket received.
"""

from __future__ import annotations

from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase
from cardy.contracts.errors import InvalidActionError, OutOfTurnError
from cardy.engine.adapter import make_engine
from tests.acceptance.t4_harness import (
    ScriptedEngine,
    SECRETS,
    Table,
    assert_hidden,
    hand_card,
    hidden_from,
    make_state,
    public,
    session,
    start,
)

SEED = 918273645


def _real_engine(hand_size: int = 3) -> Any:
    deck = [{"face": f"FACE{n:03d}Z"} for n in range(1, 21)]
    return make_engine(
        GameConfig(
            deck_size=20, initial_hand_size=hand_size, min_players=2, max_players=4,
            shuffle_seed=SEED, deck=deck,
        )
    )


def _tokens(cards: Any) -> list[str]:
    return [token for c in cards for token in (c.card_id, c.attributes["face"])]


def _hidden(engine: Any, viewer: int) -> list[str]:
    """Other hands and the draw pile, as they are right now."""
    state = engine.get_state()
    cards = list(state.deck.cards)
    for player in state.players:
        if player.player_id != f"player-{viewer}":
            cards += player.hand.cards
    return [*_tokens(cards), str(SEED), "shuffle_seed", "custom_state"]


def _check(engine: Any, players: list, seen: list[int]) -> None:
    """Check the bytes that arrived since the last call."""
    for i, player in enumerate(players):
        assert_hidden(player.raw[seen[i] :], _hidden(engine, i + 1), f"player-{i + 1}")
        seen[i] = len(player.raw)


def test_real_game_start_and_play_show_no_hidden_cards() -> None:
    engine = _real_engine()
    with session(engine) as players:
        seen = [0, 0, 0]
        start(players)
        _check(engine, players, seen)
        card = engine.get_state().players[0].hand.cards[0].card_id
        players[0].action("play", {"card_ids": [card]})
        for player in players:
            player.expect("STATE_UPDATE")
        _check(engine, players, seen)


def test_real_game_error_messages_show_no_hidden_cards() -> None:
    engine = _real_engine()
    with session(engine) as players:
        start(players)
        seen = [len(p.raw) for p in players]
        state = engine.get_state()
        theirs = state.players[2].hand.cards[0]
        drawn = state.deck.cards[0]
        attempts = [
            (0, "play", {"card_ids": [theirs.card_id]}),
            (0, "play", {"card_ids": [drawn.card_id]}),
            (0, "play", {"card_ids": []}),
            (0, "no-such-action", {}),
            (1, "play", {"card_ids": [theirs.card_id]}),
        ]
        faces = [c.attributes["face"] for c in (*state.deck.cards, *(
            card for p in state.players for card in p.hand.cards))]
        for index, action_type, payload in attempts:
            players[index].action(action_type, payload)
            players[index].expect("ERROR")
            assert_hidden(players[index].raw[seen[index] :], faces, f"player-{index + 1}")
            seen[index] = len(players[index].raw)


def test_real_game_over_and_leave_show_no_hidden_cards() -> None:
    engine = _real_engine(hand_size=1)
    with session(engine) as players:
        seen = [0, 0, 0]
        start(players)
        _check(engine, players, seen)
        card = engine.get_state().players[0].hand.cards[0].card_id
        players[0].action("play", {"card_ids": [card]})
        for player in players:
            assert player.expect("STATE_UPDATE")["phase"] == "FINISHED"
            over = player.expect("GAME_OVER")
            assert set(over) == {"phase", "reason", "winner_id", "winner_username"}
            assert over == {
                "phase": "FINISHED", "reason": "empty_hand",
                "winner_id": "player-1", "winner_username": "Alice",
            }
        _check(engine, players, seen)


def test_real_game_player_leaving_shows_no_hidden_cards() -> None:
    engine = _real_engine()
    with session(engine) as players:
        start(players)
        seen = [len(p.raw) for p in players]
        gone = _tokens(engine.get_state().players[2].hand.cards)
        players[2].send("LEAVE", {})
        for i, player in enumerate(players[:2]):
            player.expect("STATE_UPDATE")
            hidden = _hidden(engine, i + 1) + gone
            assert_hidden(player.raw[seen[i] :], hidden, f"player-{i + 1}")


def _rich_state() -> Any:
    """A state with every optional part filled; holder data uses hidden tokens."""
    from cardy.contracts.engine import AvailableAction, ChoiceOption, LastAction, PendingChoice

    own = hand_card(2, 1)
    return make_state(
        active_player_id="player-1",
        public_state=public(5, -1, [{"key": "colour", "label": "Colour", "value": "red"}]),
        table=Table(()),
        last_action=LastAction("player-1", "Alice", "draw", summary="Alice drew"),
        pending_choice=PendingChoice(
            "pick", "player-2", "Pick", (ChoiceOption(own.card_id, own.attributes["face"]),)
        ),
        available_actions=(AvailableAction("choose", "Choose", (own.card_id,), 0, 1, kind="card_selection"),),
    )


def test_open_choice_never_shows_options_or_hands_to_others() -> None:
    engine = ScriptedEngine(
        _rich_state(),
        outcomes=(OutOfTurnError("Not your choice."), InvalidActionError("Bad value.")),
    )
    with session(engine) as players:
        states = start(players)
        assert states[1]["pending_choice"]["options"], "the chooser needs the options"
        assert [z for z in states[0]["zones"] if z["zone_id"] == "draw_pile"] == [{
            "zone_id": "draw_pile", "label": "Draw Pile", "layout": "facedown",
            "count": 5, "top_card": None, "cards": [],
        }]
        players[0].action("choose", {"choice_id": "pick", "value": "x"})
        assert players[0].expect("ERROR")["code"] == "OUT_OF_TURN"
        players[1].action("choose", {"choice_id": "pick", "value": "nope"})
        assert players[1].expect("ERROR")["code"] == "INVALID_ACTION"
        players[1].action("choose", {"choice_id": "pick", "value": "x"})
        for player in players:
            player.expect("STATE_UPDATE")
    for i, player in enumerate(players):
        assert_hidden(player.raw, hidden_from(i + 1), f"player-{i + 1}")


@pytest.mark.parametrize("viewer", [1, 2, 3])
def test_serializer_never_reads_secrets_into_a_payload(viewer: int) -> None:
    with session(ScriptedEngine(make_state(public_state=public(5)))) as players:
        start(players)
    player = players[viewer - 1]
    assert f"HIDFACE{viewer}1Z".encode() in player.raw, "a player must see their own cards"
    assert_hidden(player.raw, hidden_from(viewer), f"player-{viewer}")


def test_scripted_game_over_carries_no_state() -> None:
    state = make_state()
    finished = make_state(phase=GamePhase.FINISHED, winner_id="player-1", active_player_id=None)
    engine = ScriptedEngine(
        state, outcomes=(EngineResult(finished, True, "player-1", "max_turns"),)
    )
    with session(engine) as players:
        start(players)
        seen = [len(p.raw) for p in players]
        players[0].action("pass")
        for i, player in enumerate(players):
            assert player.expect("STATE_UPDATE")["phase"] == "FINISHED"
            assert set(player.expect("GAME_OVER")) == {
                "phase", "reason", "winner_id", "winner_username",
            }
            who = f"player-{i + 1}"
            # The last state shows a player their own hand and nobody else's.
            assert_hidden(player.raw[seen[i] :], hidden_from(i + 1), who)
            # GAME_OVER itself carries no card at all.
            game_over = player.raw.splitlines()[-1]
            assert_hidden(game_over, [*SECRETS, "HIDID", "HIDFACE"], who)
