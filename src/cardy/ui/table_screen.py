"""Minimal Windows console table screen and display helpers (Issue #32)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any


def _resolve_local_player_id(
    state_payload: Mapping[str, Any],
    local_player_id: str | None = None,
) -> str | None:
    if local_player_id is not None:
        return local_player_id if isinstance(local_player_id, str) and local_player_id else None

    if not isinstance(state_payload, Mapping):
        return None
    you = state_payload.get("you")
    if isinstance(you, Mapping):
        you_id = you.get("player_id")
        if isinstance(you_id, str) and you_id:
            return you_id
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def is_local_players_turn(
    state_payload: Mapping[str, Any],
    local_player_id: str | None = None,
) -> bool:
    """Return ``True`` when the local player is the active turn holder."""
    if not isinstance(state_payload, Mapping):
        return False

    phase = state_payload.get("phase")
    if isinstance(phase, str) and phase.strip().upper() in {"FINISHED", "LOBBY"}:
        return False

    resolved_local_id = _resolve_local_player_id(state_payload, local_player_id)
    if resolved_local_id is None:
        return False

    active_player_id = state_payload.get("active_player_id")
    if not isinstance(active_player_id, str) or not active_player_id:
        return False

    return active_player_id == resolved_local_id


def extract_hand_card_ids(state_payload: Mapping[str, Any]) -> list[str]:
    """Extract ordered ``card_id`` strings from ``state_payload['you']['hand']``."""
    if not isinstance(state_payload, Mapping):
        return []

    you = state_payload.get("you")
    if not isinstance(you, Mapping):
        return []

    hand = you.get("hand")
    if not isinstance(hand, Sequence) or isinstance(hand, (str, bytes, bytearray)):
        return []

    card_ids: list[str] = []
    for item in hand:
        if isinstance(item, Mapping):
            card_id = item.get("card_id")
            if isinstance(card_id, str) and card_id:
                card_ids.append(card_id)
        elif isinstance(item, str) and item:
            card_ids.append(item)
    return card_ids


def format_card_label(card: Any) -> str:
    """Return a short label for a card payload.

    Cards with string ``rank`` and ``suit`` give e.g. ``10S``; otherwise the
    ``card_id`` is used (a bare string card is returned as is).
    """
    if isinstance(card, str):
        return card
    if not isinstance(card, Mapping):
        return "(empty)"
    rank = card.get("rank")
    suit = card.get("suit")
    if isinstance(rank, str) and rank and isinstance(suit, str) and suit:
        return f"{rank}{suit[0].upper()}"
    card_id = card.get("card_id")
    if isinstance(card_id, str) and card_id:
        return card_id
    return "(empty)"


def extract_hand_labels(state_payload: Mapping[str, Any]) -> list[str]:
    """Labels for the hand cards, in the same order as ``extract_hand_card_ids``."""
    you = state_payload.get("you")
    if not isinstance(you, Mapping):
        return []
    hand = you.get("hand")
    if not isinstance(hand, Sequence) or isinstance(hand, (str, bytes, bytearray)):
        return []
    labels: list[str] = []
    for item in hand:
        if isinstance(item, Mapping):
            card_id = item.get("card_id")
            if isinstance(card_id, str) and card_id:
                labels.append(format_card_label(item))
        elif isinstance(item, str) and item:
            labels.append(item)
    return labels


def format_last_action_line(
    last_action: Any,
    player_names: Mapping[str, str] | None = None,
) -> str:
    """Return the ``Last Action: ...`` line for a ``last_action`` payload."""
    if not isinstance(last_action, Mapping):
        return "Last Action: (none)"

    raw_name = last_action.get("username")
    raw_id = last_action.get("player_id")
    if isinstance(raw_name, str) and raw_name.strip():
        name = raw_name.strip()
    elif isinstance(raw_id, str) and raw_id and player_names and raw_id in player_names:
        name = player_names[raw_id]
    elif isinstance(raw_id, str) and raw_id:
        name = raw_id
    else:
        name = "Someone"

    action_type = last_action.get("action_type")
    kind = action_type.strip().lower() if isinstance(action_type, str) else ""
    if kind == "pass":
        return f"Last Action: {name} passed"
    if kind == "play":
        raw_cards = last_action.get("cards")
        cards = (
            raw_cards
            if isinstance(raw_cards, Sequence)
            and not isinstance(raw_cards, (str, bytes, bytearray))
            else []
        )
        labels = [format_card_label(c) for c in cards]
        if labels:
            return f"Last Action: {name} played {', '.join(labels)}"
        return f"Last Action: {name} played"
    if kind:
        return f"Last Action: {name} {kind}"
    return "Last Action: (none)"


def is_ambiguous_card_label(
    selection: str,
    hand_labels: Sequence[str],
) -> bool:
    """Return True if *selection* matches the label of two or more hand cards."""
    if not isinstance(selection, str) or not isinstance(hand_labels, Sequence):
        return False
    wanted = selection.strip().casefold()
    if not wanted:
        return False
    matches = [
        label
        for label in hand_labels
        if isinstance(label, str) and label.casefold() == wanted
    ]
    return len(matches) > 1


def resolve_card_selection(
    selection: str,
    hand_card_ids: Sequence[str],
    hand_labels: Sequence[str] | None = None,
) -> str | None:
    """Resolve a 1-based index, exact ``card_id`` or displayed label.

    Labels (e.g. ``10S``) come from *hand_labels* (same order as
    *hand_card_ids*) and match case-insensitively. A label shared by two or
    more cards is ambiguous and resolves to ``None``.

    Returns the matching ``card_id`` or ``None`` if *selection* is invalid.
    """
    if not isinstance(selection, str):
        return None
    if not isinstance(hand_card_ids, Sequence) or isinstance(
        hand_card_ids, (str, bytes, bytearray)
    ):
        return None

    cleaned = selection.strip()
    if not cleaned or not hand_card_ids:
        return None

    if cleaned.isascii() and cleaned.isdigit():
        index = int(cleaned)
        if 1 <= index <= len(hand_card_ids):
            candidate = hand_card_ids[index - 1]
            return candidate if isinstance(candidate, str) else str(candidate)

    for card_id in hand_card_ids:
        if isinstance(card_id, str) and cleaned == card_id:
            return card_id

    if (
        hand_labels is not None
        and isinstance(hand_labels, Sequence)
        and not isinstance(hand_labels, (str, bytes, bytearray))
        and len(hand_labels) == len(hand_card_ids)
    ):
        wanted = cleaned.casefold()
        matches = [
            card_id
            for card_id, label in zip(hand_card_ids, hand_labels)
            if isinstance(label, str) and label.casefold() == wanted
        ]
        if len(matches) == 1:
            candidate = matches[0]
            return candidate if isinstance(candidate, str) else str(candidate)

    return None


def format_table_screen(
    state_payload: Mapping[str, Any],
    local_player_id: str | None = None,
) -> str:
    """Format a ``STATE_UPDATE`` payload into a minimal console table screen."""
    payload: Mapping[str, Any] = state_payload if isinstance(state_payload, Mapping) else {}

    raw_phase = payload.get("phase")
    phase = raw_phase.strip() if isinstance(raw_phase, str) and raw_phase.strip() else "UNKNOWN"

    you = payload.get("you")
    you_map: Mapping[str, Any] = you if isinstance(you, Mapping) else {}

    resolved_local_id = _resolve_local_player_id(payload, local_player_id)

    raw_players = payload.get("players")
    players_list: list[Mapping[str, Any]] = []
    if isinstance(raw_players, Sequence) and not isinstance(
        raw_players, (str, bytes, bytearray)
    ):
        players_list = [p for p in raw_players if isinstance(p, Mapping)]

    player_names: dict[str, str] = {}
    for player in players_list:
        pid = player.get("player_id")
        uname = player.get("username")
        if isinstance(pid, str) and pid and isinstance(uname, str) and uname:
            player_names[pid] = uname

    raw_local_username = you_map.get("username")
    if isinstance(raw_local_username, str) and raw_local_username.strip():
        local_username = raw_local_username.strip()
    elif resolved_local_id is not None and resolved_local_id in player_names:
        local_username = player_names[resolved_local_id]
    else:
        local_username = "You"

    raw_active_id = payload.get("active_player_id")
    active_player_id = (
        raw_active_id if isinstance(raw_active_id, str) and raw_active_id else None
    )

    if is_local_players_turn(payload, local_player_id=local_player_id):
        turn_line = ">>> YOUR TURN <<<"
    elif phase.upper() == "FINISHED":
        winner_id = payload.get("winner_id")
        if isinstance(winner_id, str) and winner_id:
            winner_name = player_names.get(winner_id)
            winner_label = f"{winner_name} ({winner_id})" if winner_name else winner_id
            turn_line = f"Game finished - Winner: {winner_label}"
        else:
            turn_line = "Game finished - no active turn."
    elif active_player_id is not None:
        active_name = player_names.get(active_player_id)
        if active_name:
            turn_line = f"Turn: {active_name} ({active_player_id}) - waiting..."
        else:
            turn_line = f"Turn: {active_player_id} - waiting..."
    else:
        turn_line = "Turn: (none) - waiting..."

    raw_table = payload.get("table")
    table_map: Mapping[str, Any] = raw_table if isinstance(raw_table, Mapping) else {}
    raw_table_cards = table_map.get("cards")
    fallback_count = (
        len(raw_table_cards)
        if isinstance(raw_table_cards, Sequence)
        and not isinstance(raw_table_cards, (str, bytes, bytearray))
        else 0
    )
    table_count = _safe_int(table_map.get("count"), default=fallback_count)
    if table_count < 0:
        table_count = 0

    raw_top_card = table_map.get("top_card")
    if isinstance(raw_top_card, Mapping):
        top_card_label = format_card_label(raw_top_card)
    elif isinstance(raw_top_card, str) and raw_top_card:
        top_card_label = raw_top_card
    else:
        top_card_label = "(empty)"

    opponents: list[Mapping[str, Any]] = []
    for player in players_list:
        pid = player.get("player_id")
        if resolved_local_id is not None and pid == resolved_local_id:
            continue
        opponents.append(player)

    opponent_lines: list[str] = []
    if not opponents:
        opponent_lines.append("  (none)")
    else:
        for opp in opponents:
            raw_opp_id = opp.get("player_id")
            opp_id = raw_opp_id if isinstance(raw_opp_id, str) and raw_opp_id else "unknown"
            raw_opp_name = opp.get("username")
            opp_name = (
                raw_opp_name.strip()
                if isinstance(raw_opp_name, str) and raw_opp_name.strip()
                else opp_id
            )
            card_count = max(0, _safe_int(opp.get("card_count"), default=0))
            is_opp_active = phase.upper() != "FINISHED" and (
                bool(opp.get("is_active"))
                or (active_player_id is not None and opp_id == active_player_id)
            )
            active_marker = " [ACTIVE]" if is_opp_active else ""
            passed_marker = " [PASSED]" if opp.get("has_passed") is True else ""
            if opp_name != opp_id:
                label = f"{opp_name} ({opp_id})"
            else:
                label = opp_id
            opponent_lines.append(f"  - {label}: {card_count} card(s){active_marker}{passed_marker}")

    hand_card_ids = extract_hand_card_ids(payload)
    hand_lines: list[str] = []
    if not hand_card_ids:
        hand_lines.append("  (empty hand)")
    else:
        hand_labels = extract_hand_labels(payload)
        for idx, label in enumerate(hand_labels, start=1):
            hand_lines.append(f"  {idx}. {label}")

    player_header = (
        f"{local_username} ({resolved_local_id})"
        if resolved_local_id is not None
        else local_username
    )

    lines = [
        "==================== TABLE ====================",
        f"Player: {player_header} | Phase: {phase}",
        turn_line,
        format_last_action_line(payload.get("last_action"), player_names),
        f"Table Pile: {table_count} card(s) | Top Card: {top_card_label}",
        "Opponents:",
        *opponent_lines,
        f"Your Hand ({len(hand_card_ids)}):",
        *hand_lines,
        "===============================================",
    ]
    return "\n".join(lines)


def render_table_screen(
    state_payload: Mapping[str, Any],
    local_player_id: str | None = None,
    output_fn: Callable[[str], None] = print,
) -> str:
    """Format and emit the table screen via *output_fn*, returning the rendered text."""
    rendered = format_table_screen(state_payload, local_player_id=local_player_id)
    output_fn(rendered)
    return rendered


def format_error_notice(error_payload: Mapping[str, Any]) -> str:
    """Format a server ``ERROR`` payload into a clean console notice."""
    if not isinstance(error_payload, Mapping):
        return "[ERROR:ERROR] An unknown error occurred."

    raw_code = error_payload.get("code")
    code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else "ERROR"

    raw_message = error_payload.get("message")
    message = (
        raw_message.strip()
        if isinstance(raw_message, str) and raw_message.strip()
        else "An unknown error occurred."
    )
    return f"[ERROR:{code}] {message}"


def format_game_over_notice(
    game_over_payload: Mapping[str, Any],
    local_player_id: str | None = None,
) -> str:
    """Format a ``GAME_OVER`` payload into an end-of-game console notice."""
    payload: Mapping[str, Any] = (
        game_over_payload if isinstance(game_over_payload, Mapping) else {}
    )

    raw_winner_id = payload.get("winner_id")
    winner_id = (
        raw_winner_id if isinstance(raw_winner_id, str) and raw_winner_id else None
    )
    raw_winner_name = payload.get("winner_username")
    winner_username = (
        raw_winner_name.strip()
        if isinstance(raw_winner_name, str) and raw_winner_name.strip()
        else None
    )
    raw_reason = payload.get("reason")
    reason = (
        raw_reason.strip()
        if isinstance(raw_reason, str) and raw_reason.strip()
        else "unspecified"
    )

    if winner_username and winner_id:
        winner_display = f"{winner_username} ({winner_id})"
    elif winner_username:
        winner_display = winner_username
    elif winner_id:
        winner_display = winner_id
    else:
        winner_display = None

    resolved_local = (
        local_player_id
        if isinstance(local_player_id, str) and local_player_id
        else None
    )

    if winner_display is None:
        outcome_line = "Result: Draw - no winner."
    elif resolved_local is not None and winner_id == resolved_local:
        outcome_line = f"Result: YOU WIN! ({winner_display})"
    else:
        outcome_line = f"Result: Winner is {winner_display}."

    lines = [
        "================== GAME OVER ==================",
        outcome_line,
        f"Reason: {reason}",
        "===============================================",
    ]
    return "\n".join(lines)


__all__ = [
    "format_card_label",
    "format_last_action_line",
    "extract_hand_card_ids",
    "extract_hand_labels",
    "is_ambiguous_card_label",
    "format_error_notice",
    "format_game_over_notice",
    "format_table_screen",
    "is_local_players_turn",
    "render_table_screen",
    "resolve_card_selection",
]
