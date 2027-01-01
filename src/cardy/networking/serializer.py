"""Player-specific GameState and EngineResult JSON serialization (Issue #22)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from cardy.contracts.engine import (
    CardProtocol,
    EngineResult,
    GamePhase,
    GameStateProtocol,
    LastAction,
    PendingChoice,
    thaw,
)
from cardy.contracts.errors import PlayerNotFoundError
from cardy.protocol.messages import (
    PLAYER_FIELD_TAGS,
    STATE_FIELD_LAST_ACTION,
    STATE_FIELD_PENDING_CHOICE,
    STATE_FIELD_PUBLIC_STATE,
    STATE_FIELD_ZONES,
    YOU_FIELD_AVAILABLE_ACTIONS,
)

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_DEFAULT_ACCENT = "#1e1915"
_KIND_CARD_SELECTION = "card_selection"


def _ensure_json_serializable(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate that *payload* is strictly JSON-serializable."""
    json.dumps(payload, allow_nan=False)
    return payload


def _render(
    template: str | None,
    attributes: Mapping[str, Any],
    maps: tuple[Mapping[str, Any], ...],
) -> str:
    """Fill *template* in one pass; earlier *maps* win over later ones.

    ``str.format`` is not used: a template can only name an attribute, and
    replaced text is never scanned again.
    """
    if template is None:
        return ""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in attributes:
            return ""
        value = str(attributes[name])
        for value_map in maps:
            if value in value_map.get(name, {}):
                return str(value_map[name][value])
        return value

    return _PLACEHOLDER.sub(replace, template).strip()


def _card_display(
    card_id: str,
    attributes: Mapping[str, Any],
    card_display: Mapping[str, Any],
) -> dict[str, Any]:
    display_maps = card_display.get("display_maps", {})
    center_maps = card_display.get("center_maps", {})
    symbol_maps = card_display.get("symbol_maps", {})

    def render(key: str, *maps: Mapping[str, Any]) -> str:
        return _render(card_display.get(key), attributes, maps)

    values = [str(value) for value in attributes.values()]
    plain = " ".join(values) or card_id
    corner = render("corner_template", display_maps) or (values or [""])[0] or card_id

    accent_colors = card_display.get("accent_colors", {})
    accent_attr = card_display.get("accent_attr")
    accent = accent_colors.get("default", _DEFAULT_ACCENT)
    if accent_attr in attributes:
        accent = accent_colors.get(str(attributes[accent_attr]), accent)

    badges: list[str] = []
    for name, by_value in card_display.get("badge_map", {}).items():
        if name in attributes:
            texts = by_value.get(str(attributes[name]), ())
            badges.extend([texts] if isinstance(texts, str) else texts)

    return {
        "corner_label": corner,
        "center_symbol": render("center_template", center_maps, display_maps),
        "short_label": render("short_template", symbol_maps) or plain,
        "label": render("label_template") or plain,
        "accent_hex": accent,
        "badge_pills": badges,
    }


def serialize_card(
    card: CardProtocol,
    card_display: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize a card as ``card_id``, ``attributes`` and computed ``display``."""
    attributes = thaw(card.attributes)
    return _ensure_json_serializable(
        {
            "card_id": card.card_id,
            "attributes": attributes,
            "display": _card_display(card.card_id, attributes, card_display or {}),
        }
    )


def serialize_last_action(
    last_action: LastAction | None,
    card_display: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Serialize a ``LastAction`` (or ``None``) to a JSON-safe dictionary."""
    if last_action is None:
        return None
    return _ensure_json_serializable(
        {
            "player_id": last_action.player_id,
            "username": last_action.username,
            "action_type": last_action.action_type,
            "summary": last_action.summary,
            "cards": [serialize_card(c, card_display) for c in last_action.cards],
            "details": thaw(last_action.details),
        }
    )


def _available_actions(
    state: GameStateProtocol, viewer_player_id: str
) -> list[dict[str, Any]]:
    """The active player's actions; ``[]`` for others and during a choice.

    A ``simple`` action takes no cards, so its card counts are ``null``.
    """
    if (
        state.phase != GamePhase.PLAYING
        or state.pending_choice is not None
        or viewer_player_id != state.active_player_id
    ):
        return []
    actions: list[dict[str, Any]] = []
    for action in state.available_actions:
        takes_cards = action.kind == _KIND_CARD_SELECTION
        actions.append(
            {
                "action_type": action.action_type,
                "kind": action.kind,
                "label": action.label,
                "style": action.style,
                "min_cards": action.min_cards if takes_cards else None,
                "max_cards": action.max_cards if takes_cards else None,
                "playable_card_ids": list(action.playable_card_ids),
                "params_schema": thaw(action.params_schema) or None,
                "choice_id": None,
                "options": [],
            }
        )
    return actions


def _zone(
    zone_id: str,
    label: str,
    layout: str,
    count: int,
    top_card: dict[str, Any] | None,
) -> dict[str, Any]:
    """One pile. Its ``cards`` stay empty: table cards are sent in ``table``."""
    return {
        "zone_id": zone_id,
        "label": label,
        "layout": layout,
        "count": count,
        "top_card": top_card,
        "cards": [],
    }


def _pending_choice(
    choice: PendingChoice | None, viewer_player_id: str
) -> dict[str, Any] | None:
    """The prompt is public; only the chooser receives the options."""
    if choice is None:
        return None
    options = choice.options if viewer_player_id == choice.player_id else ()
    return {
        "choice_id": choice.choice_id,
        "player_id": choice.player_id,
        "prompt": choice.prompt,
        "options": [
            {
                "value": option.value,
                "label": option.label,
                "accent_hex": option.accent_hex,
            }
            for option in options
        ],
    }


def serialize_state_for_player(
    state: GameStateProtocol,
    viewer_player_id: str,
) -> dict[str, Any]:
    """Serialize *state* into a ``STATE_UPDATE`` payload scoped to *viewer_player_id*.

    Each viewer receives their own hand and actions, the public table and state,
    and only card counts for the players. Opponents' hands and actions, the draw
    pile's cards and engine-side data are never read into the payload.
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
    card_display = state.card_display
    table_cards = [serialize_card(c, card_display) for c in state.table.cards]
    top_card_obj = state.table.top_card
    top_card = (
        serialize_card(top_card_obj, card_display)
        if top_card_obj is not None
        else None
    )
    table = {"cards": table_cards, "top_card": top_card, "count": len(table_cards)}

    public_state = state.public_state
    draw_pile_count = public_state["draw_pile_count"]
    zones = [_zone("table_pile", "Table Pile", "stack", len(table_cards), top_card)]
    if draw_pile_count is not None:
        draw_pile = _zone(
            "draw_pile", "Draw Pile", "facedown", draw_pile_count, None
        )
        zones.insert(0, draw_pile)

    payload: dict[str, Any] = {
        "phase": phase_value,
        "game_name": state.game_name,
        "active_player_id": state.active_player_id,
        "winner_id": state.winner_id,
        "you": {
            "player_id": viewer.player_id,
            "username": viewer.username,
            "hand": [serialize_card(c, card_display) for c in viewer.hand.cards],
            YOU_FIELD_AVAILABLE_ACTIONS: _available_actions(state, viewer_player_id),
        },
        "players": [
            {
                "player_id": player.player_id,
                "username": player.username,
                "card_count": len(player.hand),
                "is_active": player.player_id == state.active_player_id,
                PLAYER_FIELD_TAGS: list(player.tags),
            }
            for player in state.players
        ],
        "table": table,
        STATE_FIELD_ZONES: zones,
        STATE_FIELD_PUBLIC_STATE: {
            "draw_pile_count": draw_pile_count,
            "turn_direction": public_state["turn_direction"],
            "fields": thaw(public_state["fields"]),
        },
        STATE_FIELD_PENDING_CHOICE: _pending_choice(
            state.pending_choice, viewer_player_id
        ),
        STATE_FIELD_LAST_ACTION: serialize_last_action(state.last_action, card_display),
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
