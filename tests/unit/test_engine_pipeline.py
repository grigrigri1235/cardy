"""Default hooks and the hook pipeline in ``rules`` (#73, #72)."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction, GamePhase, RulesHooks
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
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


# --- handle_action pipeline -----------------------------------------------------


def recording_hooks(log: list[str], **overrides):
    def validate(state, action):
        log.append("validate")

    def apply(state, action):
        log.append("apply")
        return default_hooks.apply_action(state, action)

    def nxt(state, action):
        log.append("next_turn")
        return default_hooks.next_turn(state, action)

    def end(state):
        log.append("check_end")
        return default_hooks.check_end(state)

    def removed(before, after, player_id):
        log.append("on_player_removed")
        return after

    fields = dict(
        validate_action=validate,
        apply_action=apply,
        next_turn=nxt,
        check_end=end,
        on_player_removed=removed,
    )
    fields.update(overrides)
    return HookSet(**fields)


def assert_calls(log: list[str], pipeline: list[str], check: str = "validate") -> None:
    """The hooks ran in *pipeline* order; later calls only list offered actions."""
    assert log[: len(pipeline)] == pipeline
    assert set(log[len(pipeline) :]) <= {check}


def test_hook_call_order_for_a_play() -> None:
    log: list[str] = []
    new = rules.handle_action(make_state(), play("player-1", "card-001"), recording_hooks(log))
    assert_calls(log, ["validate", "apply", "check_end", "next_turn"])
    assert new.active_player_id == "player-2"
    assert new.turn_number == 1


def test_next_turn_hook_skipped_when_game_ends() -> None:
    log: list[str] = []
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"])])
    new = rules.handle_action(state, play("p1", "c1"), recording_hooks(log))
    assert log == ["validate", "apply", "check_end"]
    assert new.winner_id == "p1"


def test_pass_goes_through_hooks_and_does_not_count_as_a_turn() -> None:
    log: list[str] = []
    new = rules.handle_action(
        make_state(), passing("player-1"), recording_hooks(log, apply_action=lambda s, a: s)
    )
    assert_calls(log, ["validate", "check_end", "next_turn"])
    assert new.turn_number == 0
    assert new.active_player_id == "player-2"


@pytest.mark.parametrize("stage", ["validate_action", "apply_action", "check_end", "next_turn"])
def test_raising_hook_leaves_input_state_unchanged(stage: str) -> None:
    def boom(*args):
        raise InvalidActionError("boom")

    state = make_state()
    snapshot = make_state()
    with pytest.raises(InvalidActionError):
        rules.handle_action(state, play("player-1", "card-001"), recording_hooks([], **{stage: boom}))
    assert state == snapshot


def test_generic_checks_run_before_hooks() -> None:
    log: list[str] = []
    hooks = recording_hooks(log)
    state = make_state()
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
            rules.handle_action(state, action, hooks)
    with pytest.raises(InvalidActionError):
        rules.handle_action(make_state(phase=GamePhase.FINISHED), play("player-1", "card-001"), hooks)
    assert log == []


def test_multi_card_play_reaches_hooks() -> None:
    state = make_state(players=[("p1", "A", ["c1", "c2", "c3"]), ("p2", "B", ["c4"])])
    new = rules.handle_action(state, play("p1", "c1", "c2"), recording_hooks([], validate_action=lambda s, a: None))
    assert [c.card_id for c in new.table.cards] == ["c1", "c2"]
    assert new.turn_number == 1


def test_play_card_matches_default_pipeline() -> None:
    state = make_state()
    assert rules.play_card(state, "player-1", "card-001") == rules.handle_action(
        state, play("player-1", "card-001"), DEFAULT_HOOKS
    )


def test_default_hooks_reject_pass_through_pipeline() -> None:
    with pytest.raises(InvalidActionError):
        rules.handle_action(make_state(), passing("player-1"), DEFAULT_HOOKS)


def test_old_hook_path_offers_what_validate_action_accepts() -> None:
    def no_pass_and_not_card_002(state, action):
        if action.action_type == "pass" or "card-002" in action.payload["card_ids"]:
            raise InvalidActionError("no")

    hooks = recording_hooks([], validate_action=no_pass_and_not_card_002)
    state = make_state(
        players=[("p1", "A", ["c1", "c2"]), ("p2", "B", ["card-002", "c3"])]
    )
    new = rules.handle_action(state, play("p1", "c1"), hooks)
    assert [(a.action_type, a.playable_card_ids) for a in new.available_actions] == [
        ("play", ("c3",))
    ]
    assert new.last_action.summary == "A: Play"


# --- remove_player_with_hooks ---------------------------------------------------


def test_removal_hook_order_and_result() -> None:
    log: list[str] = []
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"]), ("p3", "C", ["c3"])])
    new = rules.remove_player_with_hooks(state, "p2", recording_hooks(log))
    assert_calls(log, ["on_player_removed", "check_end"])
    assert [p.player_id for p in new.players] == ["p1", "p3"]


def test_removal_hook_receives_before_after_and_player() -> None:
    seen = []

    def removed(before, after, player_id):
        seen.append((before, after, player_id))
        return after

    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"]), ("p3", "C", ["c3"])])
    rules.remove_player_with_hooks(state, "p1", recording_hooks([], on_player_removed=removed))
    before, after, pid = seen[0]
    assert before is state and pid == "p1"
    assert [p.player_id for p in after.players] == ["p2", "p3"]
    assert after.active_player_id == "p2"


def test_removal_with_default_hooks_equals_remove_player() -> None:
    state = make_state(players=[("p1", "A", ["c1"]), ("p2", "B", ["c2"]), ("p3", "C", ["c3"])])
    for pid in ("p1", "p2", "p3"):
        assert rules.remove_player_with_hooks(state, pid, DEFAULT_HOOKS) == rules.remove_player(state, pid)
    two = make_state()
    assert rules.remove_player_with_hooks(two, "player-1", DEFAULT_HOOKS).end_reason == "insufficient_players"


def test_removal_outside_playing_skips_hooks_and_unknown_player_raises() -> None:
    log: list[str] = []
    lobby = make_state(phase=GamePhase.LOBBY, players=[("p1", "A"), ("p2", "B")])
    new = rules.remove_player_with_hooks(lobby, "p1", recording_hooks(log))
    assert log == [] and [p.player_id for p in new.players] == ["p2"]
    with pytest.raises(PlayerNotFoundError):
        rules.remove_player_with_hooks(make_state(), "ghost", recording_hooks(log))


def test_raising_removal_hook_leaves_input_unchanged() -> None:
    def boom(before, after, pid):
        raise InvalidActionError("boom")

    state = make_state()
    snapshot = make_state()
    with pytest.raises(InvalidActionError):
        rules.remove_player_with_hooks(state, "player-1", recording_hooks([], on_player_removed=boom))
    assert state == snapshot
