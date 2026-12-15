"""Player-specific GameState and EngineResult JSON serialization (Issue #22)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from cardy.contracts.engine import (
    CUSTOM_STATE_PASSED_PLAYERS,
    CardProtocol,
    EngineResult,
    GamePhase,
    GameStateProtocol,
)
from cardy.contracts.errors import PlayerNotFoundError


def _ensure_json_serializable(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate that *payload* is strictly JSON-serializable."""
    json.dumps(payload, allow_nan=False)
    return payload


def serialize_card(card: CardProtocol) -> dict[str, Any]:
    """Serialize a ``CardProtocol`` instance to a JSON-safe dictionary.

    Uses ``card.to_dict()`` when callable and returning a mapping containing
    ``"card_id"``; otherwise falls back to ``{"card_id": card.card_id}``.
    """
    to_dict_fn = getattr(card, "to_dict", None)
    if callable(to_dict_fn):
        candidate = to_dict_fn()
        if isinstance(candidate, Mapping) and "card_id" in candidate:
            return _ensure_json_serializable(dict(candidate))
    return _ensure_json_serializable({"card_id": card.card_id})


def serialize_last_action(last_action: Any) -> dict[str, Any] | None:
    """Serialize a ``LastAction`` (or ``None``) to a JSON-safe dictionary."""
    if last_action is None:
        return None
    return _ensure_json_serializable(
        {
            "player_id": last_action.player_id,
            "username": last_action.username,
            "action_type": last_action.action_type,
            "cards": [serialize_card(card) for card in last_action.cards],
        }
    )


def _passed_player_ids(state: GameStateProtocol) -> frozenset[str]:
    custom_state = getattr(state, "custom_state", None)
    if not isinstance(custom_state, Mapping):
        return frozenset()
    raw = custom_state.get(CUSTOM_STATE_PASSED_PLAYERS)
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(item for item in raw if isinstance(item, str))


def serialize_state_for_player(
    state: GameStateProtocol,
    viewer_player_id: str,
) -> dict[str, Any]:
    """Serialize *state* into a ``STATE_UPDATE`` payload scoped to *viewer_player_id*.

    Each viewer receives their own full hand, the public table state, the active
    player ID, winner ID, and only card counts for all players (never exposing
    any opponent's hand or card IDs).
    """
    viewer = None
    for player in state.players:
        if player.player_id == viewer_player_id:
            viewer = player
            break

    if viewer is None:
        raise PlayerNotFoundError(
            f"Player '{viewer_player_id}' was not found in game state."
        )

    phase_value = (
        state.phase.value if isinstance(state.phase, GamePhase) else str(state.phase)
    )
    table_cards = [serialize_card(card) for card in state.table.cards]
    top_card_obj = state.table.top_card
    top_card = serialize_card(top_card_obj) if top_card_obj is not None else None

    passed_ids = _passed_player_ids(state)

    payload: dict[str, Any] = {
        "phase": phase_value,
        "you": {
            "player_id": viewer.player_id,
            "username": viewer.username,
            "hand": [serialize_card(card) for card in viewer.hand.cards],
        },
        "players": [
            {
                "player_id": player.player_id,
                "username": player.username,
                "card_count": len(player.hand),
                "is_active": player.player_id == state.active_player_id,
                "has_passed": player.player_id in passed_ids,
            }
            for player in state.players
        ],
        "active_player_id": state.active_player_id,
        "winner_id": state.winner_id,
        "table": {
            "cards": table_cards,
            "top_card": top_card,
            "count": len(state.table.cards),
        },
        "last_action": serialize_last_action(getattr(state, "last_action", None)),
    }
    return _ensure_json_serializable(payload)


def serialize_state_per_player(
    state: GameStateProtocol,
) -> dict[str, dict[str, Any]]:
    """Build player-specific ``STATE_UPDATE`` payloads keyed by ``player_id``."""
    return {
        player.player_id: serialize_state_for_player(state, player.player_id)
        for player in state.players
    }


def serialize_game_over(
    result: EngineResult,
    state: GameStateProtocol | None = None,
) -> dict[str, Any]:
    """Serialize an ``EngineResult`` into a ``GAME_OVER`` payload."""
    resolved_state = state if state is not None else result.state
    winner_id = (
        result.winner_id if result.winner_id is not None else resolved_state.winner_id
    )

    winner_username: str | None = None
    if winner_id is not None:
        for candidate_state in (resolved_state, result.state):
            for player in candidate_state.players:
                if player.player_id == winner_id:
                    winner_username = player.username
                    break
            if winner_username is not None:
                break

    payload: dict[str, Any] = {
        "phase": GamePhase.FINISHED.value,
        "reason": result.reason,
        "winner_id": winner_id,
        "winner_username": winner_username,
    }
    return _ensure_json_serializable(payload)


__all__ = [
    "serialize_card",
    "serialize_game_over",
    "serialize_last_action",
    "serialize_state_for_player",
    "serialize_state_per_player",
]
