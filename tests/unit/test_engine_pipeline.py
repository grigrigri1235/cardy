"""Default hooks and the hook pipeline in ``rules`` (#73, #72)."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction, GameStateProtocol, RulesHooks
from cardy.contracts.errors import InvalidActionError, InvalidCardError, PlayerNotFoundError
from cardy.engine import default_hooks, rules
from cardy.engine.hooks import DEFAULT_HOOKS, HookSet
from cardy.engine.model import make_state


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


# --- default hooks --------------------------------------------------------------


def test_default_hooks_is_a_hook_set_with_five_callables() -> None:
    assert isinstance(DEFAULT_HOOKS, HookSet)
    assert isinstance(DEFAULT_HOOKS, RulesHooks)


def test_default_validate_rejects_pass_and_multi_card() -> None:
    state = make_state()
    with pytest.raises(InvalidActionError):
        default_hooks.validate_action(state, passing("player-1"))
    with pytest.raises(InvalidActionError):
        default_hooks.validate_action(state, play("player-1", "card-001", "card-002"))
    assert default_hooks.validate_action(state, play("player-1", "card-001")) is None


def test_default_apply_moves_one_card() -> None:
    state = make_state()
    new = default_hooks.apply_action(state, play("player-1", "card-002"))
    assert new.table.top_card.card_id == "card-002"
    assert [c.card_id for c in new.players[0].hand.cards] == ["card-001"]


def test_default_next_turn_and_check_end_delegate_to_rules() -> None:
    state = make_state()
    assert default_hooks.next_turn(state, play("player-1", "card-001")) == rules.next_turn(state)
    assert default_hooks.check_end(state) == rules.check_end(state)


def test_default_on_player_removed_returns_after() -> None:
    before = make_state()
    after = rules.remove_player(before, "player-2")
    assert default_hooks.on_player_removed(before, after, "player-2") is after
