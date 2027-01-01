"""Console table screen and display helpers (#32, #138).

The screen shows what the ``STATE_UPDATE`` payload holds and knows no game.
Text from the payload is cleaned before it is shown, so that neither a player
nor a game file can send control codes to the terminal.
"""

from __future__ import annotations

import textwrap
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any

_WIDTH = 79
_MAX_NAME = 60
_MAX_TEXT = 200

# Control characters, lone surrogates and line or paragraph separators.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})
# Marks that reorder the text around them.
_BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def _clean(value: Any) -> str:
    """Return *value* as one line of text without control codes, or ``""``."""
    if not isinstance(value, str):
        return ""
    kept: list[str] = []
    for char in value:
        if char in "\t\n\r":
            kept.append(" ")
        elif (
            char not in _BIDI_CONTROLS
            and unicodedata.category(char) not in _UNSAFE_CATEGORIES
        ):
            kept.append(char)
    return "".join(kept).strip()


def _clip(value: Any, limit: int = _MAX_NAME) -> str:
    """Clean *value* and cut it to at most *limit* characters."""
    text = _clean(value)
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _wrap(line: str) -> list[str]:
    if len(line) <= _WIDTH:
        return [line]
    return textwrap.wrap(
        line, _WIDTH, subsequent_indent="    ", break_on_hyphens=False
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> Sequence[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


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
    """Return ``True`` when the local player is the holder.

    The holder is the player of an open choice, otherwise the active player.
    """
    if not isinstance(state_payload, Mapping):
        return False

    phase = state_payload.get("phase")
    if isinstance(phase, str) and phase.strip().upper() in {"FINISHED", "LOBBY"}:
        return False

    resolved_local_id = _resolve_local_player_id(state_payload, local_player_id)
    if resolved_local_id is None:
        return False

    holder_id = _mapping(state_payload.get("pending_choice")).get("player_id")
    if not isinstance(holder_id, str) or not holder_id:
        holder_id = state_payload.get("active_player_id")
    return holder_id == resolved_local_id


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
    """Return ``card['display']['short_label']``, else the ``card_id``.

    A bare string card is its own label.
    """
    if isinstance(card, str):
        return _clean(card) or "(empty)"
    if not isinstance(card, Mapping):
        return "(empty)"
    label = _clean(_mapping(card.get("display")).get("short_label"))
    return label or _clean(card.get("card_id")) or "(empty)"


def _card_text(card: Any) -> str:
    """The card's label followed by its badges, as drawn on the screen."""
    display = _mapping(card.get("display")) if isinstance(card, Mapping) else {}
    badges = (_clip(badge) for badge in _items(display.get("badge_pills")))
    parts = [_clip(format_card_label(card))]
    parts.extend(f"[{badge}]" for badge in badges if badge)
    return " ".join(parts)


def _tag_markers(tags: Any) -> str:
    names = (_clip(tag).replace("_", " ").upper() for tag in _items(tags))
    return "".join(f" [{name}]" for name in names if name)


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
            labels.append(format_card_label(item))
    return labels


def format_last_action_line(
    last_action: Any,
    player_names: Mapping[str, str] | None = None,
) -> str:
    """Return the ``Last Action: ...`` line for a ``last_action`` payload."""
    if not isinstance(last_action, Mapping):
        return "Last Action: (none)"

    raw_id = last_action.get("player_id")
    name = _clip(last_action.get("username"))
    if not name and isinstance(raw_id, str) and player_names:
        name = _clip(player_names.get(raw_id))
    name = name or _clip(raw_id) or "Someone"

    text = _clip(last_action.get("summary"), _MAX_TEXT)
    if not text:
        kind = _clip(last_action.get("action_type"))
        if not kind:
            return "Last Action: (none)"
        text = f"{name} {kind}"

    labels = [_clip(format_card_label(c)) for c in _items(last_action.get("cards"))]
    if labels:
        text = f"{text} ({', '.join(labels)})"
    return f"Last Action: {text}"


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


def _field_name(name: Any) -> str:
    text = _clip(name).replace("_", " ")
    return text[:1].upper() + text[1:]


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
        uname = _clip(player.get("username"))
        if isinstance(pid, str) and pid and uname:
            player_names[pid] = uname

    local_username = _clip(you_map.get("username"))
    if not local_username:
        local_username = player_names.get(resolved_local_id or "", "You")

    raw_active_id = payload.get("active_player_id")
    active_player_id = (
        raw_active_id if isinstance(raw_active_id, str) and raw_active_id else None
    )

    local_turn = is_local_players_turn(payload, local_player_id=local_player_id)
    finished = phase.upper() == "FINISHED"
    choice = {} if finished else _mapping(payload.get("pending_choice"))

    def named(player_id: str) -> str:
        name = player_names.get(player_id)
        shown_id = _clip(player_id)
        return f"{name} ({shown_id})" if name else shown_id

    if local_turn:
        turn_line = ">>> YOUR TURN <<<"
    elif finished:
        winner_id = payload.get("winner_id")
        if isinstance(winner_id, str) and winner_id:
            turn_line = f"Game finished - Winner: {named(winner_id)}"
        else:
            turn_line = "Game finished - no active turn."
    elif choice:
        chooser_id = choice.get("player_id")
        chooser = player_names.get(chooser_id) if isinstance(chooser_id, str) else None
        chooser = chooser or _clip(chooser_id) or "Someone"
        turn_line = f"Waiting for {chooser}: {_clip(choice.get('prompt'), _MAX_TEXT)}"
    elif active_player_id is not None:
        turn_line = f"Turn: {named(active_player_id)} - waiting..."
    else:
        turn_line = "Turn: (none) - waiting..."

    zones = _mapping(payload.get("zones"))
    table_map = _mapping(zones.get("table_pile")) or _mapping(payload.get("table"))
    table_count = max(
        0,
        _safe_int(table_map.get("count"), default=len(_items(table_map.get("cards")))),
    )
    raw_top_card = table_map.get("top_card")
    top_card_text = _card_text(raw_top_card) if raw_top_card else "(empty)"

    public_state = _mapping(payload.get("public_state"))
    public_lines: list[str] = []
    draw_count = public_state.get("draw_pile_count")
    if draw_count is None:
        draw_count = _mapping(zones.get("draw_pile")).get("count")
    if _safe_int(draw_count, default=-1) >= 0:
        public_lines.append(f"Draw Pile: {draw_count} card(s)")
    for zone_name, zone in zones.items():
        count = _safe_int(_mapping(zone).get("count"), default=-1)
        if zone_name not in ("table_pile", "draw_pile") and count >= 0:
            public_lines.append(f"{_field_name(zone_name)}: {count} card(s)")
    direction = {1: "->", -1: "<-"}.get(_safe_int(public_state.get("turn_direction")))
    if direction:
        public_lines.append(f"Direction: {direction}")
    for field_name, value in _mapping(public_state.get("fields")).items():
        if value is not None:
            public_lines.append(
                f"{_field_name(field_name)}: {_clip(str(value), _MAX_TEXT)}"
            )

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
            card_count = max(0, _safe_int(opp.get("card_count"), default=0))
            is_opp_active = not finished and (
                bool(opp.get("is_active"))
                or (active_player_id is not None and opp_id == active_player_id)
            )
            active_marker = " [ACTIVE]" if is_opp_active else ""
            opponent_lines.append(
                f"  - {named(opp_id)}: {card_count} card(s)"
                f"{active_marker}{_tag_markers(opp.get('tags'))}"
            )

    hand_cards = [
        item
        for item in _items(you_map.get("hand"))
        if extract_hand_card_ids({"you": {"hand": [item]}})
    ]
    hand_lines = [
        f"  {idx}. {_card_text(card)}" for idx, card in enumerate(hand_cards, start=1)
    ] or ["  (empty hand)"]

    choice_lines: list[str] = []
    action_lines: list[str] = []
    if local_turn:
        if choice:
            choice_lines.append(_clip(choice.get("prompt"), _MAX_TEXT))
            for idx, option in enumerate(_items(choice.get("options")), start=1):
                label = _clip(_mapping(option).get("label"), _MAX_TEXT)
                choice_lines.append(f"  {idx}. {label}")
        for action in _items(you_map.get("available_actions")):
            action_type = _clip(_mapping(action).get("action_type"))
            if action_type:
                label = _clip(_mapping(action).get("label"))
                action_lines.append(f"  {action_type} - {label}")
        if action_lines:
            action_lines.insert(0, "Actions:")

    player_header = (
        f"{local_username} ({_clip(resolved_local_id)})"
        if resolved_local_id is not None
        else local_username
    )

    local_tags = next(
        (
            p.get("tags")
            for p in players_list
            if resolved_local_id is not None and p.get("player_id") == resolved_local_id
        ),
        None,
    )

    lines = [
        "==================== TABLE ====================",
        f"Player: {player_header} | Phase: {_clip(phase)}{_tag_markers(local_tags)}",
        turn_line,
        format_last_action_line(payload.get("last_action"), player_names),
        f"Table Pile: {table_count} card(s) | Top Card: {top_card_text}",
        *public_lines,
        "Opponents:",
        *opponent_lines,
        f"Your Hand ({len(hand_cards)}):",
        *hand_lines,
        *choice_lines,
        *action_lines,
        "===============================================",
    ]
    return "\n".join(part for line in lines for part in _wrap(line))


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

    code = _clean(error_payload.get("code")) or "ERROR"
    message = _clean(error_payload.get("message")) or "An unknown error occurred."
    return f"[ERROR:{code}] {message}"


def format_game_over_notice(
    game_over_payload: Mapping[str, Any],
    local_player_id: str | None = None,
) -> str:
    """Format a ``GAME_OVER`` payload into an end-of-game console notice."""
    payload: Mapping[str, Any] = (
        game_over_payload if isinstance(game_over_payload, Mapping) else {}
    )

    winner_id = _clip(payload.get("winner_id")) or None
    winner_username = _clip(payload.get("winner_username")) or None
    reason = _clip(payload.get("reason"), _MAX_TEXT) or "unspecified"

    if winner_username and winner_id:
        winner_display = f"{winner_username} ({winner_id})"
    elif winner_username:
        winner_display = winner_username
    elif winner_id:
        winner_display = winner_id
    else:
        winner_display = None

    resolved_local = _clip(local_player_id) or None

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
