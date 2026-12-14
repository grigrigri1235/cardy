"""President on the real engine adapter, in memory (#80).

``make_engine`` with ``configs/president.json``. Full seeded rounds are played
by a simple bot. Scripted scenarios put known hands into the engine first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, InvalidCardError, OutOfTurnError
from cardy.engine.adapter import EngineAdapter, make_engine
from cardy.engine.model import Card, make_state
from cardy.games import president

CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "president.json"


def seeded_config(seed: int) -> GameConfig:
    data = GameConfig.from_json_file(CONFIG_PATH).to_dict()
    data["shuffle_seed"] = seed
    return GameConfig.from_dict(data)


def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def pass_(player_id: str) -> GameAction:
    return GameAction(player_id, "pass", {})


def started(count: int, seed: int = 1) -> EngineAdapter:
    engine = make_engine(seeded_config(seed))
    engine.start_game([(f"p{i}", f"User{i}") for i in range(1, count + 1)])
    return engine


def rigged(hands: dict[str, list[str]]) -> EngineAdapter:
    """An engine whose players hold the given ranks (card ids are ``<player>-<n>``)."""
    config = GameConfig.from_json_file(CONFIG_PATH)
    engine = make_engine(config)
    engine.start_game([(pid, pid.upper()) for pid in hands])
    players = [
        (
            pid,
            pid.upper(),
            [Card(f"{pid}-{i}", {"rank": r, "suit": "spades"}) for i, r in enumerate(ranks)],
        )
        for pid, ranks in hands.items()
    ]
    engine._state = make_state(config=config, players=players)
    return engine


def card_of(engine: EngineAdapter, player_id: str, rank: str) -> str:
    for player in engine.get_state().players:
        if player.player_id == player_id:
            for card in player.hand.cards:
                if card.attribute("rank") == rank:
                    return card.card_id
    raise AssertionError(f"{player_id} holds no {rank}")


def do_play(engine: EngineAdapter, player_id: str, rank: str) -> Any:
    return engine.handle_action(play(player_id, card_of(engine, player_id, rank)))


def passed(engine: EngineAdapter) -> tuple[str, ...]:
    return tuple(engine.get_state().custom_state["passed_player_ids"])


def _order(card: Card) -> int:
    """Lowest first; a 2 is kept for last because it beats everything."""
    return 99 if card.attribute("rank") == "2" else president.rank_value(card)


def bot_move(engine: EngineAdapter) -> None:
    """Play the lowest legal card, else pass."""
    state = engine.get_state()
    me = next(p for p in state.players if p.player_id == state.active_player_id)
    for card in sorted(me.hand.cards, key=_order):
        try:
            result = engine.handle_action(play(me.player_id, card.card_id))
        except InvalidCardError:
            continue
        assert result.state.last_action.action_type == "play"
        return
    engine.handle_action(pass_(me.player_id))


# --- full seeded rounds ---------------------------------------------------------


@pytest.mark.parametrize("count", [2, 3, 4])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_full_round_reaches_an_empty_hand_win(count: int, seed: int) -> None:
    engine = started(count, seed)
    state = engine.get_state()
    assert all(len(p.hand) == 13 for p in state.players)
    assert len(state.deck) == 52 - 13 * count
    for _ in range(2000):
        if engine.get_state().phase is GamePhase.FINISHED:
            break
        bot_move(engine)
    final = engine.get_state()
    assert final.phase is GamePhase.FINISHED
    assert final.end_reason == "empty_hand"
    winner = next(p for p in final.players if p.player_id == final.winner_id)
    assert len(winner.hand) == 0
    assert final.active_player_id is None


def test_no_card_is_ever_created_during_a_round() -> None:
    engine = started(3, seed=5)
    while engine.get_state().phase is not GamePhase.FINISHED:
        bot_move(engine)
        s = engine.get_state()
        total = len(s.deck) + len(s.table.cards) + sum(len(p.hand) for p in s.players)
        # A cleared table discards its cards, so the total can only shrink.
        assert total <= 52


def test_same_seed_deals_the_same_cards() -> None:
    def hands(engine: EngineAdapter) -> list[list[str]]:
        return [[c.card_id for c in p.hand.cards] for p in engine.get_state().players]

    assert hands(started(3, 9)) == hands(started(3, 9))


# --- scripted round: passes, sub-round reset, illegal moves, a 2 ----------------

HANDS = {
    "a": ["5", "9", "K", "3", "8"],
    "b": ["7", "J", "3", "4"],
    "c": ["4", "Q", "2"],
}


def test_scripted_round_with_passes_resets_and_a_two() -> None:
    engine = rigged(HANDS)

    do_play(engine, "a", "5")
    do_play(engine, "b", "7")
    engine.handle_action(pass_("c"))
    assert passed(engine) == ("c",)
    assert engine.get_state().active_player_id == "a"

    do_play(engine, "a", "9")
    do_play(engine, "b", "J")
    # c has passed and is skipped, so the turn comes straight back to a.
    assert engine.get_state().active_player_id == "a"
    do_play(engine, "a", "K")
    result = engine.handle_action(pass_("b"))

    # Everybody except the holder passed: table cleared, a opens a new sub-round.
    state = result.state
    assert state.table.cards == ()
    assert passed(engine) == ()
    assert state.active_player_id == "a"
    assert state.last_action.action_type == "pass"
    assert state.last_action.player_id == "b"

    # Empty-table pass is rejected and nothing changes.
    before = engine.get_state()
    with pytest.raises(InvalidActionError):
        engine.handle_action(pass_("a"))
    assert engine.get_state() == before

    do_play(engine, "a", "3")
    do_play(engine, "b", "4")
    # A 2 beats anything, clears the table and c plays again.
    result = do_play(engine, "c", "2")
    state = result.state
    assert state.table.cards == ()
    assert passed(engine) == ()
    assert state.active_player_id == "c"
    assert state.last_action.cards[0].attribute("rank") == "2"

    do_play(engine, "c", "Q")
    # a holds only an 8, which is lower than the Q.
    before = engine.get_state()
    with pytest.raises(InvalidCardError):
        do_play(engine, "a", "8")
    assert engine.get_state() == before
    engine.handle_action(pass_("a"))
    engine.handle_action(pass_("b"))
    assert engine.get_state().active_player_id == "c"
    assert engine.get_state().table.cards == ()

    result = do_play(engine, "c", "4")
    assert result.game_over
    assert result.winner_id == "c"
    assert result.reason == "empty_hand"


def test_out_of_turn_and_multi_card_plays_are_rejected() -> None:
    engine = rigged(HANDS)
    before = engine.get_state()
    with pytest.raises(OutOfTurnError):
        engine.handle_action(pass_("b"))
    with pytest.raises(InvalidActionError):
        engine.handle_action(play("a", "a-0", "a-1"))
    assert engine.get_state() == before


def test_final_two_wins_at_once() -> None:
    engine = rigged({"a": ["2"], "b": ["5", "6"]})
    result = do_play(engine, "a", "2")
    assert result.game_over and result.winner_id == "a"


# --- disconnects -----------------------------------------------------------------

THREE = {"a": ["5", "9", "K"], "b": ["6", "7", "Q"], "c": ["4", "J", "3"]}


def test_last_play_holder_disconnect_keeps_the_turn_and_clears_the_holder() -> None:
    engine = rigged(THREE)
    do_play(engine, "a", "5")
    engine.handle_action(pass_("b"))
    engine.handle_action(pass_("c"))
    assert engine.get_state().table.cards == ()  # reset: a leads
    do_play(engine, "a", "9")
    do_play(engine, "b", "Q")
    result = engine.remove_player("b")
    state = result.state
    assert not result.game_over
    assert state.active_player_id == "c"
    assert state.table.top_card.card_id == "b-2"
    assert state.custom_state["last_play_player_id"] is None


def test_disconnect_leaving_everyone_passed_resets_for_the_holder() -> None:
    engine = rigged(THREE)
    do_play(engine, "a", "5")
    do_play(engine, "b", "6")
    engine.handle_action(pass_("c"))
    result = engine.remove_player("a")
    state = result.state
    assert not result.game_over
    assert state.active_player_id == "b"
    assert state.table.cards == ()
    assert passed(engine) == ()


def test_active_player_disconnect_gives_the_turn_to_the_holder_after_reset() -> None:
    engine = rigged(THREE)
    do_play(engine, "a", "5")
    engine.handle_action(pass_("b"))
    result = engine.remove_player("c")
    assert result.state.active_player_id == "a"
    assert result.state.table.cards == ()
    assert passed(engine) == ()


def test_disconnect_down_to_one_player_ends_the_game() -> None:
    engine = rigged({"a": ["5", "9"], "b": ["6", "7"]})
    do_play(engine, "a", "5")
    result = engine.remove_player("b")
    assert result.game_over
    assert result.winner_id == "a"
    assert result.state.phase is GamePhase.FINISHED


def test_play_after_game_over_is_rejected() -> None:
    engine = rigged({"a": ["2"], "b": ["5", "6"]})
    do_play(engine, "a", "2")
    with pytest.raises(InvalidActionError):
        engine.handle_action(pass_("b"))
