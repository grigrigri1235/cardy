"""Acceptance tests for #138: the console draws what the server sends and nothing else.

Every state below belongs to an invented game, so nothing can be right by knowing a game.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import threading
from typing import Any

import pytest

from cardy.networking.client import CardyClient
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.events import run_table_session
from cardy.ui.table_screen import format_card_label

REPO = Path(__file__).resolve().parents[2]


# --- made-up state messages --------------------------------------------------


def card(card_id: str, short: str, badges: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "card_id": card_id,
        "attributes": {"flavor": short.strip("~"), "heft": "7"},
        "display": {
            "corner_label": "c",
            "center_symbol": "*",
            "short_label": short,
            "label": short,
            "accent_hex": "#123456",
            "badge_pills": list(badges),
        },
    }


def action(
    action_type: str,
    label: str,
    playable: tuple[str, ...] = (),
    min_cards: int = 0,
    max_cards: int = 0,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    takes_cards = max_cards > 0
    return {
        "action_type": action_type,
        "kind": "card_selection" if takes_cards else "simple",
        "label": label,
        "style": "primary" if takes_cards else "secondary",
        "playable_card_ids": list(playable),
        "min_cards": min_cards if takes_cards else None,
        "max_cards": max_cards if takes_cards else None,
        "params_schema": params,
        "choice_id": None,
        "options": [],
    }


def zone(zone_id: str, label: str, layout: str, count: int, top: Any = None) -> dict[str, Any]:
    return {
        "zone_id": zone_id,
        "label": label,
        "layout": layout,
        "count": count,
        "top_card": top,
        "cards": [],
    }


def field(key: str, label: str, value: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "value": value}


HAND = [card("k-1", "~umami~", ("shiny",)), card("k-2", "~brine~"), card("k-3", "~smoke~")]

ACTIONS = [
    action("peek", "Lift The Tarp"),
    action("barter", "Barter One", ("k-1",), 1, 1),
    action("fling", "Fling Away", ("k-2", "k-3"), 1, 1),
    action("bundle", "Bundle The Lot", ("k-1", "k-2", "k-3"), 2, 3),
]


def player(pid: str, name: str, active: bool, tags: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "player_id": pid,
        "username": name,
        "card_count": 3,
        "is_active": active,
        "tags": list(tags),
    }


def state(**changes: Any) -> dict[str, Any]:
    """A full STATE_UPDATE of the invented game 'moonmarket', my turn."""
    base = {
        "phase": "PLAYING",
        "game_name": "moonmarket",
        "active_player_id": "p1",
        "winner_id": None,
        "you": {
            "player_id": "p1",
            "username": "Ada",
            "hand": HAND,
            "available_actions": ACTIONS,
        },
        "players": [player("p1", "Ada", True), player("p2", "Bo", False)],
        "table": {"cards": [], "top_card": None, "count": 0},
        "zones": [
            zone("table_pile", "Table Pile", "stack", 0),
            zone("lantern_row", "Lantern Row", "grid", 2),
        ],
        "public_state": {"draw_pile_count": None, "turn_direction": 1, "fields": []},
        "pending_choice": None,
        "last_action": None,
    }
    base.update(changes)
    return copy.deepcopy(base)


def with_hand(hand: list[dict[str, Any]], actions: list[dict[str, Any]]) -> dict[str, Any]:
    return state(
        you={"player_id": "p1", "username": "Ada", "hand": hand, "available_actions": actions}
    )


def their_turn(**changes: Any) -> dict[str, Any]:
    return state(
        active_player_id="p2",
        players=[player("p1", "Ada", False), player("p2", "Bo", True)],
        you={"player_id": "p1", "username": "Ada", "hand": HAND, "available_actions": []},
        **changes,
    )


def choice(player_id: str, options: bool = True) -> dict[str, Any]:
    return {
        "choice_id": "pick_lantern",
        "player_id": player_id,
        "prompt": "Which lantern goes dark?",
        "options": [
            {"value": "lnt_n", "label": "Northern", "accent_hex": None},
            {"value": "lnt_s", "label": "Southern", "accent_hex": "#00ff00"},
        ]
        if options
        else [],
    }


# --- console harness ---------------------------------------------------------


class ScriptedClient(CardyClient):
    """A real CardyClient with the socket replaced: records every envelope sent."""

    def __init__(self, *incoming: WireMessage) -> None:
        super().__init__()
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self._script = list(incoming)
        self._alive = True

    @property
    def player_id(self) -> str:
        return "p1"

    @property
    def is_connected(self) -> bool:
        return self._alive

    def send(self, msg_type: Any, payload: Any = None) -> None:
        self.sent.append((getattr(msg_type, "value", msg_type), json.loads(json.dumps(payload))))
        self._script.append(
            WireMessage(MessageType.GAME_OVER, {"phase": "FINISHED", "winner_id": None})
        )

    def receive(self, timeout: float | None = None) -> WireMessage | None:
        if self._script:
            return self._script.pop(0)
        self._alive = False
        return None

    def poll_messages(self) -> list[WireMessage]:
        return []


class Run:
    def __init__(self, payload: dict[str, Any], answers: list[str] | Any) -> None:
        self.client = ScriptedClient()
        self.prompts: list[str] = []
        self.out: list[str] = []
        queue = None if callable(answers) else list(answers)

        def _input(prompt: str = "") -> str:
            self.prompts.append(prompt)
            assert len(self.prompts) <= 12, f"console keeps asking: {self.text}"
            if queue is None:
                return answers(self, prompt)
            return queue.pop(0) if queue else "q"

        run_table_session(
            self.client, input_fn=_input, output_fn=self.out.append, initial_state=payload
        )

    @property
    def text(self) -> str:
        return "\n".join(str(item) for item in self.out)

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()


def screen(payload: dict[str, Any]) -> Run:
    return Run(payload, ["q"])


def sends(action_type: str, **payload: Any) -> list[tuple[str, dict[str, Any]]]:
    return [("ACTION", {"action_type": action_type, "payload": payload})]


# --- the two source files ----------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [r"\brank\b", r"\bsuit\b", r"\[PASS" r"ED\]", r"_PASS" r"_COMMAND", r"send" r"_pass", r"send" r"_play"],
)
def test_console_sources_contain_no_game_specific_word(pattern: str) -> None:
    hits = [
        f"{name}:{number}"
        for name in ("table_screen.py", "events.py")
        for number, line in enumerate(
            (REPO / "src/cardy/ui" / name).read_text(encoding="utf-8").splitlines(), 1
        )
        if re.search(pattern, line)
    ]
    assert not hits, f"expected no {pattern!r} in the console files, found at {hits}"


# --- drawing -----------------------------------------------------------------


def test_card_label_is_the_servers_short_label() -> None:
    assert format_card_label(card("k-9", "3 umami moons")) == "3 umami moons"


@pytest.mark.parametrize("display", [None, {}, {"short_label": ""}])
def test_card_without_short_label_shows_card_id_even_with_rank_and_suit(display: Any) -> None:
    raw = {"card_id": "k-9", "rank": "Q", "suit": "hearts", "attributes": {"rank": "Q"}}
    if display is not None:
        raw["display"] = display
    assert format_card_label(raw) == "k-9"


def test_hand_and_top_card_are_drawn_with_short_labels() -> None:
    top = card("k-7", "~ash~", ("rare",))
    pile = {"cards": [top], "top_card": top, "count": 1}
    zones = [
        zone("table_pile", "Table Pile", "stack", 1, top),
        zone("lantern_row", "Lantern Row", "grid", 2),
    ]
    run = screen(state(table=pile, zones=zones))
    assert "Table Pile: 1 card(s) | Top Card: ~ash~" in run.text
    for number, label in enumerate(("~umami~", "~brine~", "~smoke~"), 1):
        assert f"  {number}. {label}" in run.text, f"hand card {number} should read {label}"


def test_player_tags_are_upper_case_bracketed_in_order_after_active() -> None:
    players = [player("p1", "Ada", False), player("p2", "Bo", True, ("on_fire", "cursed"))]
    run = screen(their_turn() | {"players": players})
    assert "  - Bo (p2): 3 card(s) [ACTIVE] [ON FIRE] [CURSED]" in run.lines, run.text


def test_passed_flag_from_an_old_server_draws_no_marker() -> None:
    bo = player("p2", "Bo", False) | {"has_" "passed": True}
    run = screen(state(players=[player("p1", "Ada", True), bo]))
    assert "PASSED" not in run.text


@pytest.mark.parametrize(
    ("summary", "cards", "expected"),
    [
        ("traded a lantern", [], "Last Action: Bo traded a lantern"),
        ("bartered", ["~ash~"], "Last Action: Bo bartered ~ash~"),
        ("bundled", ["~ash~", "~fog~"], "Last Action: Bo bundled ~ash~, ~fog~"),
        ("", [], "Last Action: Bo hum_loudly"),
        ("", ["~ash~"], "Last Action: Bo hum_loudly ~ash~"),
    ],
)
def test_last_action_line(summary: str, cards: list[str], expected: str) -> None:
    last = {
        "player_id": "p2",
        "username": "Bo",
        "action_type": "hum_loudly",
        "cards": [card(f"x-{i}", c) for i, c in enumerate(cards)],
        "summary": summary,
        "details": {},
    }
    run = screen(state(last_action=last))
    assert expected in run.lines, f"expected line {expected!r}, got:\n{run.text}"


def test_no_last_action_reads_none() -> None:
    assert "Last Action: (none)" in screen(state()).lines


@pytest.mark.parametrize(("direction", "arrow"), [(1, "->"), (-1, "<-")])
def test_public_state_is_drawn_after_the_table_pile(direction: int, arrow: str) -> None:
    public = {
        "draw_pile_count": 17,
        "turn_direction": direction,
        "fields": [
            field("market_mood", "Mood of the Market", "grim"),
            field("tolls_paid", "Tolls Paid", 0),
            field("hidden_moon", "Hidden Moon", None),
        ],
    }
    run = screen(state(public_state=public))
    pile = next(i for i, line in enumerate(run.lines) if line.startswith("Table Pile"))
    after = run.lines[pile + 1 :]
    for expected in (
        "Draw Pile: 17 card(s)",
        f"Direction: {arrow}",
        "Lantern Row: 2 card(s)",
        "Mood of the Market: grim",
        "Tolls Paid: 0",
    ):
        assert expected in after, f"expected {expected!r} after Table Pile:\n{run.text}"
    assert "hidden moon" not in run.text.lower(), "a null field must not be drawn"


def test_empty_draw_pile_is_drawn_and_a_missing_one_is_not() -> None:
    public = {"draw_pile_count": 0, "turn_direction": 1, "fields": []}
    assert "Draw Pile: 0 card(s)" in screen(state(public_state=public)).lines
    run = screen(state())
    assert "Direction: ->" in run.lines, run.text
    assert "Draw Pile" not in run.text


def test_my_turn_lists_the_servers_actions_and_no_others() -> None:
    run = screen(state())
    assert "Actions:" in run.lines, run.text
    start = run.lines.index("Actions:") + 1
    assert run.lines[start : start + 4] == [
        f"  {a['action_type']} - {a['label']}" for a in ACTIONS
    ], run.text
    assert not any(line.startswith("  pass") for line in run.lines)


def test_other_players_turn_lists_no_actions_and_asks_nothing() -> None:
    run = screen(their_turn())
    assert "Actions:" not in run.lines
    assert run.prompts == [] and run.client.sent == []


def test_very_long_name_and_card_text_are_drawn_whole_and_playable() -> None:
    name = "Bartholomew" * 60
    text = "very long card text " * 100 + "end"
    long_card = card("k-1", text)
    payload = with_hand([long_card], [action("barter", "Barter", ("k-1",), 1, 1)])
    payload["players"][1]["username"] = name
    payload["players"][1]["tags"] = ["napping"]
    assert format_card_label(long_card) == text
    run = Run(payload, [text])
    assert f"  - {name} (p2): 3 card(s) [NAPPING]" in run.lines
    assert f"  1. {text}" in run.lines
    assert run.client.sent == sends("barter", card_ids=["k-1"])


# --- input -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "action_type", "card_ids"),
    [
        ("1", "barter", ["k-1"]),
        ("2", "fling", ["k-2"]),
        ("~smoke~", "fling", ["k-3"]),
        ("k-2", "fling", ["k-2"]),
        ("1,2", "bundle", ["k-1", "k-2"]),
        ("~umami~, k-2, 3", "bundle", ["k-1", "k-2", "k-3"]),
    ],
)
def test_cards_go_to_the_first_action_that_accepts_them(
    typed: str, action_type: str, card_ids: list[str]
) -> None:
    run = Run(state(), [typed])
    assert run.client.sent == sends(action_type, card_ids=card_ids), run.text


def test_unplayable_card_goes_to_first_card_action_so_the_server_can_refuse() -> None:
    actions = [
        action("peek", "Lift The Tarp"),
        action("barter", "Barter One", ("k-1",), 1, 1),
        action("fling", "Fling Away", ("k-1",), 1, 1),
    ]
    run = Run(with_hand(HAND, actions), ["3"])
    assert run.client.sent == sends("barter", card_ids=["k-3"]), run.text


@pytest.mark.parametrize("typed", ["peek", "PEEK", "Lift The Tarp", "lift the tarp"])
def test_action_without_cards_is_sent_by_type_or_label_in_any_case(typed: str) -> None:
    run = Run(state(), [typed])
    assert run.client.sent == sends("peek"), run.text


def test_action_that_needs_cards_asks_for_them() -> None:
    run = Run(state(), ["Fling Away", "2"])
    assert run.client.sent == sends("fling", card_ids=["k-2"]), run.text
    assert len(run.prompts) == 2


@pytest.mark.parametrize(
    ("typed", "action_type", "card_ids"),
    [
        ("bundle 1,3", "bundle", ["k-1", "k-3"]),
        ("Bundle The Lot ~brine~,~smoke~", "bundle", ["k-2", "k-3"]),
        ("FLING k-3", "fling", ["k-3"]),
    ],
)
def test_action_followed_by_cards_sends_that_action(
    typed: str, action_type: str, card_ids: list[str]
) -> None:
    run = Run(state(), [typed])
    assert run.client.sent == sends(action_type, card_ids=card_ids), run.text


def test_card_match_wins_over_action_match() -> None:
    actions = [action("moo", "Moo"), action("barter", "Barter", ("k-1",), 1, 1)]
    run = Run(with_hand([card("k-1", "moo")], actions), ["moo"])
    assert run.client.sent == sends("barter", card_ids=["k-1"]), run.text


@pytest.mark.parametrize(
    "typed",
    ["", "xyzzy", "pass", "play", "0", "99", "1,99", "barterx", "bundle 9", "Lift The"],
)
def test_wrong_typing_says_invalid_sends_nothing_and_asks_again(typed: str) -> None:
    run = Run(state(), [typed, "q"])
    assert run.client.sent == [], f"{typed!r} must send nothing"
    assert len(run.prompts) == 2, f"{typed!r} must be asked again"
    assert any(line.startswith("Invalid") for line in run.lines), run.text


def test_card_label_shared_by_two_cards_is_called_ambiguous() -> None:
    hand = [card("k-1", "~twin~"), card("k-2", "~twin~")]
    run = Run(with_hand(hand, [action("barter", "Barter", ("k-1", "k-2"), 1, 1)]), ["~twin~"])
    assert run.client.sent == []
    assert "ambiguous" in run.text


@pytest.mark.parametrize("word", ["q", "QUIT"])
def test_quit_sends_nothing(word: str) -> None:
    run = Run(state(), [word])
    assert run.client.sent == [] and len(run.prompts) == 1


# --- parameters --------------------------------------------------------------

PARAMS = {
    "hue": {
        "type": "option",
        "label": "Choose a hue",
        "options": [{"value": "vrm", "label": "Vermilion"}, {"value": "ocr", "label": "Ochre"}],
    },
    "marbles": {"type": "integer", "label": "How many marbles", "min": 1, "max": 9},
    # no "label" and no "required": the name is the label and it is required
    "password_word": {"type": "string"},
    "footnote": {"type": "string", "label": "Optional footnote", "required": False},
}


@pytest.mark.parametrize(
    ("first", "takes_cards"), [("conjure", False), ("conjure 2", True)]
)
def test_required_parameters_are_asked_by_label_and_sent_flat(
    first: str, takes_cards: bool
) -> None:
    replies = {"Choose a hue": "ocr", "How many marbles": "4", "password_word": "sesame"}
    asked: list[str] = []
    seen = [0]

    def answer(run: Run, prompt: str) -> str:
        new = "\n".join(str(x) for x in run.out[seen[0] :]) + "\n" + prompt
        seen[0] = len(run.out)
        if len(run.prompts) == 1:
            return first
        # the prompt names the parameter; if it does not, look at what was just printed
        for source in (prompt, new):
            for label, reply in replies.items():
                if label in source and label not in asked:
                    asked.append(label)
                    return reply
        return "q"

    spec = (
        action("conjure", "Conjure", ("k-2",), 1, 1, PARAMS)
        if takes_cards
        else action("conjure", "Conjure", params=PARAMS)
    )
    run = Run(with_hand(HAND, [spec]), answer)
    expected: dict[str, Any] = {"hue": "ocr", "marbles": 4, "password_word": "sesame"}
    if takes_cards:
        expected["card_ids"] = ["k-2"]
    assert run.client.sent == sends("conjure", **expected), (
        f"expected every required parameter asked by label and sent flat; asked {asked}\n"
        f"{run.text}\n{run.prompts}"
    )


# --- choices -----------------------------------------------------------------


def choosing(player_id: str = "p1", active: str = "p1") -> dict[str, Any]:
    payload = state(pending_choice=choice(player_id, options=player_id == "p1"))
    payload["active_player_id"] = active
    payload["you"]["available_actions"] = []
    return payload


def test_open_choice_shows_prompt_and_numbered_options() -> None:
    run = screen(choosing())
    everything = run.text + "\n" + "\n".join(run.prompts)
    assert "Which lantern goes dark?" in everything
    for number, label in ((1, "Northern"), (2, "Southern")):
        assert re.search(rf"(?m)^\W*{number}\W+{label}", everything), (
            f"expected option {number} to read {label}:\n{everything}"
        )


@pytest.mark.parametrize("typed", ["2", "lnt_s", "Southern"])
@pytest.mark.parametrize("active", ["p1", "p2"])
def test_choice_answer_is_sent_as_choose_by_the_named_player(typed: str, active: str) -> None:
    run = Run(choosing(active=active), [typed])
    assert run.client.sent == sends("choose", choice_id="pick_lantern", value="lnt_s"), run.text


@pytest.mark.parametrize("typed", ["", "3", "Western"])
def test_wrong_choice_answer_sends_nothing_and_asks_again(typed: str) -> None:
    run = Run(choosing(), [typed, "q"])
    assert run.client.sent == []
    assert len(run.prompts) == 2, f"{typed!r} must be asked again:\n{run.text}"
    assert any(line.startswith("Invalid") for line in run.lines), run.text


@pytest.mark.parametrize("active", ["p1", "p2"])
def test_others_see_who_is_choosing_and_are_not_asked(active: str) -> None:
    run = screen(choosing(player_id="p2", active=active))
    assert "Waiting for Bo: Which lantern goes dark?" in run.text, run.text
    assert run.prompts == [] and run.client.sent == []
