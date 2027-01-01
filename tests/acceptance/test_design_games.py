"""The design document's President and Taki load unchanged and play to the end.

The players only do what the engine offers them. In Taki they draw until
somebody can play a "change color" card, so the color choice is reached.
"""

from __future__ import annotations

import dataclasses
import logging
import random
from collections import Counter

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import ACTION_CHOOSE, GameAction, GamePhase
from cardy.engine.adapter import make_engine
from tests.acceptance.design_support import block_text

_COLORS = {"red", "blue", "green", "yellow"}
_MAX_MOVES = 3000


def _engine(tmp_path, game, seed, players):
    path = tmp_path / f"{game}.json"
    path.write_text(block_text(game), encoding="utf-8")
    config = GameConfig.from_json_file(path)
    engine = make_engine(dataclasses.replace(config, shuffle_seed=seed))
    engine.start_game([(f"p{i}", f"Player {i}") for i in range(1, players + 1)])
    return engine


def _is_wild(card):
    return card.attributes.get("value") == "change_color"


def _choose(state, seed, used):
    choice = state.pending_choice
    assert {option.value for option in choice.options} == _COLORS
    value = choice.options[(seed + used["choose"]) % len(choice.options)].value
    return GameAction(
        choice.player_id, ACTION_CHOOSE, {"choice_id": choice.choice_id, "value": value}
    )


def _move(state, game, rng, seed, used):
    if state.pending_choice is not None:
        return _choose(state, seed, used)
    actor = state.active_player_id
    hand = {
        card.card_id: card
        for player in state.players
        if player.player_id == actor
        for card in player.hand.cards
    }
    plays = [
        (action.action_type, card_id)
        for action in state.available_actions
        if action.max_cards > 0
        for card_id in action.playable_card_ids
    ]
    others = [a.action_type for a in state.available_actions if a.max_cards == 0]
    assert plays or others, f"the engine offers {actor} nothing to do"

    if game == "taki" and not used["choose"]:
        wild = [play for play in plays if _is_wild(hand[play[1]])]
        if wild:
            plays = wild
        elif others:
            plays = []
    if plays and (not others or (game == "taki" and not used["choose"])
                  or rng.random() < 0.75):
        action_type, card_id = rng.choice(plays)
        return GameAction(actor, action_type, {"card_ids": [card_id]})
    return GameAction(actor, rng.choice(others), {})


def _play_to_end(engine, game, seed, used=None):
    rng = random.Random(seed)
    used = Counter() if used is None else used
    for _ in range(_MAX_MOVES):
        state = engine.get_state()
        if state.phase is GamePhase.FINISHED:
            return state, used
        action = _move(state, game, rng, seed, used)
        engine.handle_action(action)
        used[action.action_type] += 1
    pytest.fail(f"{game} did not finish in {_MAX_MOVES} moves: {dict(used)}")


def _check_won(state):
    assert state.phase is GamePhase.FINISHED
    assert state.end_reason == "empty_hand"
    winner = next(p for p in state.players if p.player_id == state.winner_id)
    assert len(winner.hand.cards) == 0


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("players", [2, 3, 4])
@pytest.mark.parametrize("game", ["president", "taki"])
def test_design_game_plays_to_the_end(tmp_path, game, players, seed):
    engine = _engine(tmp_path, game, seed, players)

    state, used = _play_to_end(engine, game, seed)

    _check_won(state)
    expected = {"play", "pass"} if game == "president" else {"play", "draw", "choose"}
    assert expected <= set(used), f"never used: {expected - set(used)}"


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("game", ["president", "taki"])
def test_design_game_goes_on_after_players_leave(tmp_path, caplog, game, seed):
    engine = _engine(tmp_path, game, seed, 4)
    rng = random.Random(seed)
    used = Counter()
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            for _ in range(5):
                action = _move(engine.get_state(), game, rng, seed, used)
                engine.handle_action(action)
                used[action.action_type] += 1
            engine.remove_player(engine.get_state().active_player_id)
        state, _ = _play_to_end(engine, game, seed, used)

    _check_won(state)
    assert len(state.players) == 2
    assert "Dropped" not in caplog.text, "a removal rule failed and was dropped"
