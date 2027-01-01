"""#135: President runs from configs/president.json alone and plays as before.

``data/president_games.json`` holds full seeded games played with the Python
rules at commit 80755a6 through ``make_engine``, some with players leaving.
The replay tests run the same actions on the JSON rules and compare every state.
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, InvalidCardError, InvalidConfigError, OutOfTurnError
from cardy.engine import rules
from cardy.engine.adapter import make_engine
from cardy.engine.model import Card, make_state

ROOT = Path(__file__).resolve().parents[2]
PRESIDENT = ROOT / "configs" / "president.json"
DATA = json.loads((Path(__file__).parent / "data" / "president_games.json").read_text(encoding="utf-8"))

# Built from pieces so that the "no leftover references" search does not find this file.
GAMES_PKG = "cardy." + "games"
OLD_PATTERN = "cardy\\." + "games\\|engine\\." + "hooks\\|default" + "_hooks"
HOOKS_KEY = "hook" "s"

DECK = json.loads(r"""
{ "groups":[{ "cartesian":{ "suit":["clubs","diamonds","hearts","spades"],
    "rank":["2","3","4","5","6","7","8","9","10","J","Q","K","A"] }, "copies":1 }] }
""")

RULES = json.loads(r"""
{
  "orderings":{ "ranks":["3","4","5","6","7","8","9","10","J","Q","K","A"] },
  "initial_vars":{ "holder_id":null }, "turn_order":{ "skip_tagged":"passed" },
  "actions": {
    "play":{ "kind":"card_selection", "style":"primary", "min_cards":1, "max_cards":1, "past_tense":"played",
      "validate":[{"when":"card.rank == '2' or in_ordering('ranks', card.rank)", "error_type":"invalid_card", "error_message":"Unknown rank."},
        {"when":"top_card == null or card.rank == '2' or order_index('ranks', card.rank) >= order_index('ranks', top_card.rank)", "error_type":"invalid_card", "error_message":"Must beat/match top card or play 2."}],
      "effects":[{"do":"move_cards","to":"table"},{"do":"set_var","name":"holder_id","value":"player.id"},
        {"if":"card.rank == '2'","then":[{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"},{"do":"repeat_turn"}]}] },
    "pass":{ "kind":"simple", "label":"Pass", "style":"secondary", "counts_as_turn":false, "past_tense":"passed",
      "validate":[{"when":"top_card != null","error_type":"invalid_action","error_message":"Cannot pass on empty table."}],
      "effects":[{"do":"add_player_tag","player":"player.id","tag":"passed"},
        {"if":"player_exists(vars.holder_id) and count(without(players_without_tag('passed'), vars.holder_id)) == 0",
         "then":[{"do":"set_turn","player":"vars.holder_id"},{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"}],
         "else":[{"if":"not player_exists(vars.holder_id) and count(players_without_tag('passed')) <= 1",
           "then":[{"do":"set_turn","player":"first(players_without_tag('passed')) ?? next_player_id(player.id)"},{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"}]}]}] }
  },
  "triggers":{ "on_player_removed":[
    {"if": "player_count >= 2", "then": [
      {"if": "vars.holder_id == removed_player_id", "then": [
        {"do": "set_var", "name": "holder_id", "value": "null"}]},
      {"if": "count(without(players_without_tag('passed'), vars.holder_id)) == 0 or (vars.holder_id == null and count(players_without_tag('passed')) <= 1)",
       "then": [
        {"do": "set_turn", "player": "vars.holder_id ?? first(players_without_tag('passed')) ?? next_player_id(removed_player_id)"},
        {"do": "clear_pile", "pile": "table"},
        {"do": "clear_all_player_tags", "tag": "passed"},
        {"do": "set_var", "name": "holder_id", "value": "null"}
       ],
       "else": [
        {"if": "has_tag(active_player_id, 'passed')", "then": [
          {"do": "set_turn", "player": "next_player_id(active_player_id, 'passed')"}]}
       ]}
    ]}
  ] },
  "public_state_view":[{ "key":"round_holder", "label":"Round Holder", "value":"player_name(vars.holder_id)" }]
}
""")

CARD_DISPLAY = {
    "corner_template": "{rank}", "center_template": "{suit}",
    "short_template": "{rank}{suit}", "label_template": "{rank} of {suit}",
    "display_maps": {"suit": {"spades": "♠", "clubs": "♣", "hearts": "♥", "diamonds": "♦"}},
    "symbol_maps": {"suit": {"spades": "S", "clubs": "C", "hearts": "H", "diamonds": "D"}},
    "accent_attr": "suit",
    "accent_colors": {"hearts": "#99221e", "diamonds": "#99221e", "clubs": "#1e1915", "spades": "#1e1915"},
    "badge_map": {"rank": {"2": "CLEAR"}},
}


def fields(state) -> dict:
    return {f["key"]: f["value"] for f in state.public_state["fields"]}


def raw_config() -> dict:
    return json.loads(PRESIDENT.read_text(encoding="utf-8"))


def json_config(**changes) -> GameConfig:
    """The shipped President config; fails unless it is pure JSON rules."""
    raw = raw_config()
    assert HOOKS_KEY not in raw, "configs/president.json must have no 'hooks' key"
    assert "rules" in raw, "configs/president.json must hold its rules under 'rules'"
    raw.update(changes)
    return GameConfig.from_dict(raw)


def cid(number: int) -> str:
    return f"card-{number:03d}"


# --- the config file -------------------------------------------------------------


def test_top_level_values_are_unchanged_and_there_are_no_hooks() -> None:
    raw = raw_config()
    assert HOOKS_KEY not in raw, "configs/president.json must have no 'hooks' key"
    assert (raw["game_name"], raw["deck_size"], raw["initial_hand_size"]) == ("president", 52, 13)
    assert (raw["min_players"], raw["max_players"]) == (2, 4)
    assert raw["deck"] == DECK
    deck = GameConfig.from_dict(raw).deck
    assert [f"{c['rank']} {c['suit']}" for c in deck] == DATA["deck"], "the cards must be unchanged, in order"


@pytest.mark.parametrize("key", sorted(RULES))
def test_rules_section_matches_requirements(key: str) -> None:
    assert raw_config().get("rules", {}).get(key) == RULES[key], f"rules.{key} must equal the agreed President rules"


def test_rules_has_no_other_keys() -> None:
    assert sorted(raw_config().get("rules", {})) == sorted(RULES)


def test_card_display_matches_requirements() -> None:
    assert raw_config().get("card_display") == CARD_DISPLAY


def test_sample_config_has_no_hooks_and_president_loads() -> None:
    assert HOOKS_KEY not in json.loads((ROOT / "configs" / "sample.json").read_text(encoding="utf-8"))
    make_engine(json_config())


# --- the old code is gone --------------------------------------------------------


@pytest.mark.parametrize("path", [
    "src/cardy/games/president.py", "src/cardy/engine/hooks.py", "src/cardy/engine/default" + "_hooks.py",
])
def test_old_python_file_is_deleted(path: str) -> None:
    assert not (ROOT / path).exists(), f"{path} must be removed with git rm"


def test_games_package_has_no_python_files() -> None:
    assert list((ROOT / "src" / "cardy" / "games").glob("**/*.py")) == [], f"{GAMES_PKG} must be gone"


# Exact lines that name the old package only as text; nothing imports it.
ALLOWED_TEST_LINES = {
    ("tests/unit/test_zero_leak_audit.py",
     f'if module == "{GAMES_PKG}" or module.startswith("{GAMES_PKG}."):'),
    ("tests/unit/test_zero_leak_audit.py", f'("import {GAMES_PKG}.president", "games-path"),'),
    ("tests/unit/test_zero_leak_audit.py", f"('NAME = \"{GAMES_PKG}\"', \"games-path\"),"),
}


def test_no_leftover_references_in_repo() -> None:
    result = subprocess.run(
        ["git", "grep", "-n", OLD_PATTERN, "--", "src", "tests", "configs"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert result.returncode in (0, 1), "git grep failed:\n" + result.stderr
    left = []
    for hit in result.stdout.splitlines():
        path, _, text = hit.split(":", 2)
        if (path, text.strip()) not in ALLOWED_TEST_LINES:
            left.append(hit)
    assert left == [], "git grep must find no reference to the deleted modules:\n" + "\n".join(left)


def test_engine_does_not_load_code_dynamically() -> None:
    found = []
    for path in (ROOT / "src" / "cardy" / "engine").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            found += [path.name for n in names if n.split(".")[0] == "import" "lib"]
    assert found == [], "the engine must have no dynamic hook loading left"


def test_hook_removal_function_is_deleted() -> None:
    assert not hasattr(rules, "remove_player_with_hooks")


def test_config_with_hooks_is_rejected_not_ignored() -> None:
    raw = raw_config()
    raw.pop("rules", None)
    raw[HOOKS_KEY] = {"validate_action": "builtins:print"}
    with pytest.raises(InvalidConfigError):
        make_engine(GameConfig.from_dict(raw))


@pytest.mark.parametrize("path, names", [
    ("tests/unit/test_president_rules.py", """
        rank_order_is_3_to_ace any_card_allowed_on_empty_table higher_rank_is_allowed equal_rank_is_allowed
        lower_rank_is_rejected_and_state_unchanged ten_beats_nine_not_string_order more_than_one_card_is_rejected
        empty_card_ids_is_rejected card_not_in_hand_is_rejected unknown_rank_is_rejected out_of_turn_is_rejected
        last_card_wins_immediately pass_on_empty_table_is_rejected no_auto_pass_player_without_legal_card_keeps_turn
        two_players_pass_resets_and_holder_leads pass_does_not_move_cards_or_count_turn
        three_players_passed_player_is_skipped_until_reset three_players_reset_when_all_others_pass
        disconnect_of_passed_player_drops_them_from_passed_list
        holder_disconnects_everyone_else_passed_next_seat_leads disconnect_down_to_one_player_ends_game
        two_clears_table_and_same_player_keeps_the_turn two_as_final_card_wins_at_once_even_over_ace"""),
    ("tests/integration/test_president_game.py", """
        full_round_reaches_an_empty_hand_win scripted_round_with_passes_resets_and_a_two final_two_wins_at_once
        last_play_holder_disconnect_keeps_the_turn_and_clears_the_holder
        active_player_disconnect_gives_the_turn_to_the_holder_after_reset
        three_clients_play_president_to_a_win_over_tcp"""),
])
def test_old_president_scenarios_are_kept_and_load_from_json(path: str, names: str) -> None:
    source = (ROOT / path).read_text(encoding="utf-8")
    defined = {n.name for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    missing = [n for n in names.split() if f"test_{n}" not in defined]
    assert missing == [], f"scenarios removed from {path}: {missing}"
    assert GAMES_PKG not in source and "HookSet" not in source, f"{path} must load President from JSON"


# --- replay of real games played at 80755a6 --------------------------------------


def check_state(state, want: dict, where: str) -> None:
    seats = [[p.player_id, len(p.hand)] for p in state.players]
    assert seats == want["seats"], f"{where}: seats and hand sizes"
    assert state.active_player_id == want["to"], f"{where}: whose turn it is"
    assert state.turn_number == want["turn"], f"{where}: turn_number"
    assert [c.card_id for c in state.table.cards] == [cid(n) for n in want["table"]], f"{where}: table"
    assert sorted(p.player_id for p in state.players if "passed" in p.tags) == want["passed"], f"{where}: passed tags"
    holder = state.vars.get("holder_id")
    # The recording kept the holder after a 2; an empty table now has none.
    assert holder == (want["holder"] if want["table"] else None), f"{where}: vars.holder_id"
    present = [p for p, _ in want["seats"]]
    if holder is None or holder in present:
        name = None if holder is None else "User" + holder[1:]
        assert fields(state)["round_holder"] == name, f"{where}: public round_holder is a username"
    assert state.public_state["draw_pile_count"] is None, f"{where}: President has no draw pile"
    assert (state.winner_id, state.end_reason) == (want["win"], want["end"]), f"{where}: result"
    assert (state.phase is GamePhase.FINISHED) == (want["end"] is not None), f"{where}: phase"
    last = state.last_action
    got = None if last is None else [last.player_id, last.action_type, [c.card_id for c in last.cards]]
    expected = want["last"] and [want["last"][0], want["last"][1], [cid(n) for n in want["last"][2]]]
    assert got == expected, f"{where}: last_action"
    if last is not None:
        assert last.summary == {"play": "played", "pass": "passed"}[last.action_type], f"{where}: summary"
    offered = [(a.action_type, sorted(a.playable_card_ids)) for a in state.available_actions]
    legal = [("play", sorted(cid(n) for n in want["play"]))] if want["play"] else []
    legal += [("pass", [])] if want["pass"] else []
    assert offered == legal, f"{where}: available_actions"


def check_rejections(engine, want: dict, where: str) -> None:
    if want["end"] is not None:
        return
    before = engine.get_state()
    player = next(p for p in before.players if p.player_id == want["to"])
    legal = {cid(n) for n in want["play"]}
    bad = next((c.card_id for c in player.hand.cards if c.card_id not in legal), None)
    if bad is not None:
        with pytest.raises(InvalidCardError):
            engine.handle_action(GameAction(player.player_id, "play", {"card_ids": [bad]}))
    if not want["pass"]:
        with pytest.raises(InvalidActionError):
            engine.handle_action(GameAction(player.player_id, "pass", {}))
    assert engine.get_state() is before, f"{where}: a rejected action must change nothing"


@pytest.mark.parametrize("game", DATA["games"], ids=lambda g: f"seed{g['seed']}-{g['players']}p")
def test_recorded_game_replays_identically(game: dict) -> None:
    engine = make_engine(json_config(shuffle_seed=game["seed"]))
    state = engine.start_game([(f"p{i}", f"User{i}") for i in range(1, game["players"] + 1)])
    assert [[c.card_id for c in p.hand.cards] for p in state.players] == [
        [cid(n) for n in hand] for hand in game["hands"]
    ], "the same seed must deal the same hands"
    want = game["start"]
    check_state(state, want, "at the start")
    for index, (move, after) in enumerate(game["steps"], start=1):
        check_rejections(engine, want, f"before step {index}")
        if move[0] == "leave":
            result = engine.remove_player(move[1])
        else:
            payload = {"card_ids": [cid(move[2])]} if move[0] == "play" else {}
            result = engine.handle_action(GameAction(move[1], move[0], payload))
        want = after
        check_state(result.state, want, f"step {index} {move}")
        assert result.game_over == (want["end"] is not None), f"step {index}: game_over"


# --- hand-made situations --------------------------------------------------------


class Table:
    """A game with chosen hands (ranks), driven by the JSON rules."""

    def __init__(self, *hands: str) -> None:
        config = json_config()
        from cardy.interpreter import RuleInterpreter

        self.interpreter = RuleInterpreter(config)
        players = [
            (f"p{i}", f"User{i}", [Card(f"p{i}-{j}", {"rank": r, "suit": "spades"}) for j, r in enumerate(hand.split())])
            for i, hand in enumerate(hands, start=1)
        ]
        self.state = make_state(config=config, players=players)

    def card(self, player: str, rank: str) -> str:
        hand = next(p for p in self.state.players if p.player_id == player).hand.cards
        return next(c.card_id for c in hand if c.attribute("rank") == rank)

    def act(self, player: str, action: str, *card_ids: str):
        payload = {"card_ids": list(card_ids)} if action == "play" else {}
        self.state = rules.handle_action(self.state, GameAction(player, action, payload), self.interpreter)
        return self.state

    def play(self, player: str, rank: str):
        return self.act(player, "play", self.card(player, rank))

    def leave(self, player: str):
        self.state = rules.remove_player(self.state, player, self.interpreter)
        return self.state

    def view(self):
        s = self.state
        return (
            s.active_player_id,
            [c.attribute("rank") for c in s.table.cards],
            sorted(p.player_id for p in s.players if "passed" in p.tags),
            s.vars.get("holder_id"),
        )


def test_opening_a_round_takes_any_card_but_no_pass() -> None:
    game = Table("3 9", "4 5")
    with pytest.raises(InvalidActionError):
        game.act("p1", "pass")
    game.play("p1", "9")
    assert game.view() == ("p2", ["9"], [], "p1")
    assert game.state.turn_number == 1
    assert fields(game.state)["round_holder"] == "User1"


def test_equal_or_higher_rank_only() -> None:
    game = Table("9 3", "8 9 10")
    game.play("p1", "9")
    with pytest.raises(InvalidCardError):
        game.play("p2", "8")
    game.play("p2", "9")
    assert game.view() == ("p1", ["9", "9"], [], "p2")


@pytest.mark.parametrize("count", [2, 3])
def test_a_set_of_equal_cards_cannot_be_played_at_once(count: int) -> None:
    game = Table("5 5 5 K", "6 7")
    with pytest.raises(InvalidActionError):
        game.act("p1", "play", *[f"p1-{i}" for i in range(count)])


def test_unknown_rank_and_out_of_turn_are_rejected() -> None:
    game = Table("Z 5", "6 7")
    with pytest.raises(InvalidCardError):
        game.play("p1", "Z")
    with pytest.raises(OutOfTurnError):
        game.play("p2", "6")


def test_passing_skips_the_player_until_the_round_ends() -> None:
    game = Table("5 K A", "6 J Q", "7 8 9")
    game.play("p1", "5")
    game.act("p2", "pass")
    assert game.view() == ("p3", ["5"], ["p2"], "p1")
    assert game.state.turn_number == 1, "a pass is not counted as a turn"
    game.play("p3", "7")
    game.play("p1", "K")
    assert game.view() == ("p3", ["5", "7", "K"], ["p2"], "p1")


def test_round_ends_when_all_others_pass_and_the_holder_leads() -> None:
    game = Table("K 3", "4 5", "6 7")
    game.play("p1", "K")
    game.act("p2", "pass")
    game.act("p3", "pass")
    assert game.view() == ("p1", [], [], None)
    assert fields(game.state)["round_holder"] is None
    game.play("p1", "3")


def test_two_clears_the_round_and_the_same_player_goes_again() -> None:
    game = Table("A 3", "2 5 6", "7 8")
    game.play("p1", "A")
    game.play("p2", "2")
    assert game.view() == ("p2", [], [], None)
    assert game.state.turn_number == 2
    with pytest.raises(InvalidActionError):
        game.act("p2", "pass")
    game.play("p2", "5")


def test_first_empty_hand_wins_and_ends_the_game() -> None:
    game = Table("2", "A K", "Q J")
    state = game.play("p1", "2")
    assert (state.phase, state.winner_id, state.end_reason) == (GamePhase.FINISHED, "p1", "empty_hand")
    assert state.active_player_id is None
    assert state.available_actions == ()
    assert len(state.players) == 3, "no further places are played out"


def test_holder_leaving_keeps_the_table_and_clears_the_holder() -> None:
    game = Table("9 3", "J 4", "Q 5")
    game.play("p1", "9")
    game.leave("p1")
    assert game.view() == ("p2", ["9"], [], None)
    assert game.state.turn_number == 1


def test_active_player_leaving_can_end_the_round() -> None:
    game = Table("9 3", "J 4", "Q 5")
    game.play("p1", "9")
    game.act("p2", "pass")
    game.leave("p3")
    assert game.view() == ("p1", [], [], None)


def test_leaving_until_one_player_remains_ends_the_game() -> None:
    game = Table("9 3", "J 4")
    state = game.leave("p1")
    assert (state.phase, state.winner_id, state.end_reason) == (GamePhase.FINISHED, "p2", "insufficient_players")
