# Cardy

**Cardy** is a multiplayer, turn-based card game engine written in Python. A game is one JSON file: its cards, how they look, and its rules. A host runs a TCP server, and each player connects from the console or from a browser page.

## How It Works

The rules live in the `rules` section of the config file. Cardy checks them and runs them with its own small interpreter. A game needs no Python code.

- The **config file** names the deck, the actions a player can take, when each is allowed and what it does.
- The **engine** deals, keeps the turn order and applies the rules on the server.
- The **server** sends each player their own hand, the public table state and the actions they can take now.
- The **console** and **web** interfaces show what the server sends. They know no game.

| Config | Game | Players |
|---|---|---|
| [`configs/sample.json`](configs/sample.json) | Blank cards, play one card per turn | 2-4 |
| [`configs/president.json`](configs/president.json) | President | 2-4 |
| [`configs/taki.json`](configs/taki.json) | Taki Core, the basic game of Taki | 2-4 |

In each of these games the first player to empty their hand wins. A game also ends when fewer than 2 players are left.

## Prerequisites

- **Python 3.11 or newer** (`python --version`)
- **Git**

The console game needs no third-party packages. The web interface needs the optional `web` packages.

## Installation

1. Clone the repository and enter the project directory:

   ```bash
   git clone https://github.com/grigrigri1235/cardy.git
   cd cardy
   ```

2. Create and activate a virtual environment:

   - **Windows (PowerShell):**
     ```powershell
     python -m venv .venv
     .venv\Scripts\Activate.ps1
     ```
   - **Windows (Command Prompt):**
     ```cmd
     python -m venv .venv
     .venv\Scripts\activate.bat
     ```
   - **Linux / macOS:**
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```

3. Install Cardy, for the console only:

   ```bash
   pip install -e .
   ```

   Or for the console and the web interface:

   ```bash
   pip install -e ".[web]"
   ```

## Running Cardy

```bash
cardy                # console (the same as: cardy --ui console)
cardy --ui web       # browser page
```

`python -m cardy` works in place of `cardy`. Run it from the repository root, where the `configs/` folder is. You need at least 2 players, on one machine or on one network. Console and web players can join the same game.

| Option | Meaning |
|---|---|
| `--ui console` / `--ui web` | Interface to start. Default: `console`. |
| `--bind-host HOST` | Address the game server listens on when you host. Default: `127.0.0.1`. |
| `--bind-port PORT` | Port of the game server when you host. Default: `0`, any free port. |
| `--join-host HOST` | Host address offered when you join. |
| `--web-port PORT` | Local port of the web page. Default: `0`, any free port. |
| `--no-browser` | Print the web address without opening a browser. |

`cardy --help` lists the rest.

### Playing over a network

The default `127.0.0.1` accepts players from the same machine only. To let other machines join, the host adds `--bind-host 0.0.0.0`:

```bash
cardy --bind-host 0.0.0.0
cardy --ui web --bind-host 0.0.0.0
```

The others join with the host machine's LAN IP and the game server's port. With `0.0.0.0`, Cardy itself shows the address as `127.0.0.1`, so the host has to look up the LAN IP.

## Playing in the Console

To host:

1. Start `cardy` and choose `1` (**Host a game**).
2. Enter a config path, such as `configs/taki.json`.
3. Enter your username.
4. Enter the bind host and port, or press **Enter** for the defaults.
5. Give the other players the host and port from the `join address:` line.

To join, choose `2` (**Join a game**) and enter the host, the port and your username.

Then:

- In the host's lobby prompt, enter `refresh` to redraw the player list, `start` to begin once at least 2 players are in, or `quit` to leave.
- On your turn, enter a card's number, label or card id to play it.
- Enter an action's name, such as `draw` or `pass`, to take that action.
- When the game asks you to choose, enter the option's number or name.
- Enter `q` to quit.

## Playing in the Browser

Each player installs with `".[web]"` and runs their own `cardy --ui web`. It prints a `Cardy web UI:` address and opens it in your browser. The page is served to your own machine only, and the address holds a secret token, so use the whole address.

1. To host, pick a game under **Host a game**, enter your name and press **Host**. The list holds the config files in the `configs/` folder.
2. To join, enter the host address, the port and your name under **Join a game**.
3. The lobby shows the server's address and the players. The host presses **Start**.
4. On your turn, click a card to select it, then press an action button. A double-click plays a card at once. Choices open in a dialog.

Closing the page, or pressing `Ctrl+C` in the terminal, ends the program.

If the web packages are not installed, `cardy --ui web` prints how to install them and exits with code 2.

## Playing Taki Core

[`configs/taki.json`](configs/taki.json) has 92 cards in four colors: red, blue, green and yellow. Each color has two each of `1`, `3` to `9`, Stop, Change Direction (`REV`) and Plus (`+`). There are also four Change Color cards (`WILD`). Each player gets 8 cards, and a number card opens the table.

On your turn, do one of these:

- Play one card that matches the top card by color or by value. After a Change Color, match the chosen color.
- Draw one card. This ends your turn.

Special cards:

- **Stop:** the next player misses a turn.
- **Change Direction:** play goes the other way. With 2 players, you play again.
- **Plus:** you play again.
- **Change Color:** can be played on any card. You then choose the color.

When the draw pile runs out, the table cards under the top card are shuffled into a new draw pile. If no card can be drawn at all, you may `pass`.

## Playing President

Cardy ships a President ruleset in [`configs/president.json`](configs/president.json). It uses a 52-card deck with 13 cards per player and 2 to 4 players. The rules are in the `rules` section of that file.

### Host and join

1. From the repository root, start `cardy` and choose `1` (**Host a game**).
2. At the config prompt, enter `configs/president.json`. Cardy prints `Loaded config 'president' (players: 2-4, deck: 52, hand: 13).`
3. Enter a username, then the bind host and port as in [Playing in the console](#playing-in-the-console). Pass `--bind-port 5000` to `cardy` to make a fixed port the default at that prompt.
4. Note the printed `join address: <host>:<port>`.
5. The other players run `cardy`, choose `2` (**Join a game**), and enter the host, the port and a username.
6. When at least 2 players are in the lobby, the host enters `start`.

### Your turn

The table screen shows your hand as numbered cards. Each card is a rank and a suit letter: `10S` is the ten of spades, `QH` the queen of hearts. A `2` also shows `[CLEAR]`.

On your turn the prompt accepts:

- a card number, such as `3`;
- a card label, such as `10S`. If two cards in your hand share a label, Cardy asks you to use the number instead;
- a card id, such as `card-018`;
- `pass`;
- `q` to quit.

An illegal move prints an error and you are asked again. For example, if the top card is a 6 and you pick a 5 while you hold another card you could play, you see `[ERROR:INVALID_CARD] Must beat/match top card or play 2.`

### What the screen shows

```text
==================== TABLE ====================
Player: Alice (player-1) | Phase: PLAYING
Turn: Cara (player-3) - waiting...
Last Action: Bob played 6D
Table Pile: 2 card(s) | Top Card: 6D
Direction: ->
Round Holder: Bob
Opponents:
  - Bob (player-2): 12 card(s)
  - Cara (player-3): 13 card(s) [ACTIVE]
Your Hand (11):
  1. 5C
  2. 8D
  3. 5H
  4. 2H [CLEAR]
  5. AS
  6. JD
  7. QH
  8. QC
  9. 8H
  10. 8C
  11. KC
===============================================
```

- `Last Action:` shows who made the most recent move, what they did and any cards played, or `(none)` before the first move.
- `Direction:` is the order of turns.
- `Round Holder:` is the player who made the last play. The line goes away when the table is cleared.
- A player's tags are shown in capitals and square brackets after their line. President tags a player who passed, and that player sits out until the table is cleared.
- `[ACTIVE]` marks the player whose turn it is.
- `Top Card:` is the last card played, or `(empty)` when the table is clear.
- `Actions:` lists what you can do on your turn.

### Rules

- You play exactly one card per turn.
- Ranks go `3 < 4 < 5 < 6 < 7 < 8 < 9 < 10 < J < Q < K < A`. A card must have the same rank as the top card or a higher one.
- A `2` can be played on anything. It clears the table, and the same player plays again.
- You may play on an empty table with any card. You cannot pass on an empty table.
- You may pass on a non-empty table. After passing you skip turns until the table is cleared.
- When every player except the one who made the last play has passed, the table is cleared and that player leads the next sub-round.
- The first player to empty their hand wins. If a `2` is the last card, the game ends at once.

Not implemented: playing several cards at once, President/Scum roles, and card exchange between rounds.

---

## Writing a Config

This is a complete config for a small game. Save it as `configs/shapes.json` and host it.

```json
{
  "game_name": "shapes",
  "deck_size": 24,
  "initial_hand_size": 4,
  "min_players": 2,
  "max_players": 4,
  "deck": {
    "groups": [
      {"cartesian": {"shape": ["circle", "square", "star"], "size": ["1", "2"]}, "copies": 4}
    ]
  },
  "card_display": {
    "corner_template": "{size}",
    "center_template": "{shape}",
    "short_template": "{shape} {size}",
    "label_template": "{shape}, size {size}",
    "center_maps": {"shape": {"circle": "●", "square": "■", "star": "★"}},
    "accent_attr": "shape",
    "accent_colors": {"circle": "#99221e", "square": "#234f7a", "star": "#28613b"},
    "badge_map": {"shape": {"star": "AGAIN"}}
  },
  "rules": {
    "actions": {
      "play": {
        "kind": "card_selection",
        "style": "primary",
        "past_tense": "played",
        "min_cards": 1,
        "max_cards": 1,
        "validate": [
          {
            "when": "top_card == null or card.shape == top_card.shape or card.size == top_card.size",
            "error_type": "invalid_card",
            "error_message": "Match the shape or the size."
          }
        ],
        "effects": [
          {"do": "move_cards"},
          {"do": "repeat_turn", "if": "card.shape == 'star'"}
        ]
      },
      "draw": {
        "label": "Draw",
        "past_tense": "drew a card",
        "effects": [
          {"do": "draw_cards", "player": "player.id", "count": 1, "auto_recycle": true, "keep_top": 1}
        ]
      }
    }
  }
}
```

### Fields

| Field | Meaning |
|---|---|
| `deck_size` | Required. Number of cards. It must equal the number of cards in `deck`. |
| `initial_hand_size` | Required. Cards dealt to each player. `initial_hand_size * max_players` cannot exceed `deck_size`. |
| `min_players`, `max_players` | Required. At least 2. |
| `game_name` | Name of the game. Default: `cardy`. |
| `end_condition` | Only `"empty_hand"`, the default. |
| `max_turns` | Turn limit, or `null` for none. At the limit the player with the fewest cards wins, and a tie is a draw. |
| `shuffle_seed` | Integer for a repeatable shuffle, or `null` for a random one. |
| `deck` | A list of cards, each an object of text attributes, or `{"groups": [...]}` (see below). `null` gives blank cards. |
| `card_display` | How cards look. See below. |
| `rules` | The game's rules. Without it, a turn is playing any one card. |

Each group of a `deck` has `cartesian` or `cards`:

| Key | Meaning |
|---|---|
| `cartesian` | `{attribute: [values]}`. One card for each combination. |
| `cards` | A list of cards, in order. |
| `copies` | Times each card of the group appears. Default: 1. |

### `card_display`

Every slot is optional. In a template, `{name}` stands for the card's attribute `name`.

| Slot | Meaning |
|---|---|
| `corner_template` | Text in the card's corner (web). |
| `center_template` | Text in the middle of the card (web). |
| `short_template` | Short name, used in the console and in the last action. |
| `label_template` | Full name of the card (web tooltip). It shows the attribute values as they are. |
| `display_maps` | Replaces attribute values with other text, in `corner_template` and `center_template`. |
| `center_maps` | Replacements for `center_template` only. They come before `display_maps`. |
| `symbol_maps` | Replacements for `short_template` only. |
| `badge_map` | Small labels for cards with a given value: a text or a list of texts. |
| `accent_attr` | The attribute that picks the card's color (web). |
| `accent_colors` | A `#rrggbb` color for each value of `accent_attr`, with an optional `default`. |

A map is written as `{attribute: {value: text}}`.

### `rules`

Only `actions` is required.

| Section | Meaning |
|---|---|
| `actions` | What a player can do. See below. |
| `choices` | Questions to a player: `prompt`, `options` (a list of texts), `on_resolve` (effects, where `choice` is the picked text), and `on_cancel` for when the player leaves without answering. |
| `setup` | `{"effects": [...]}`, run after the deal. |
| `initial_vars` | Values the game remembers, and what they start as. Read one as `vars.name`. |
| `turn_order` | `skip_tagged` names a player tag whose holders miss their turns. |
| `orderings` | Ranked lists of values, to compare cards: `order_index('ranks', card.rank)`. |
| `triggers` | `on_player_removed`: effects run when a player leaves. |
| `public_state_view` | A list of values shown to every player, each with `key`, `label` and `value`. |

Each action has these keys:

| Key | Meaning |
|---|---|
| `effects` | Required. What the action does. |
| `past_tense` | Required. Text for the last action, such as `drew a card`. |
| `label` | Button text. Default: made from the action's name. |
| `kind` | `card_selection` (the player picks cards, `max_cards` at least 1) or `simple`. Default: `card_selection` if `max_cards` is above 0, else `simple`. |
| `style` | `primary` or `secondary`. Default: `primary` for `card_selection`, else `secondary`. |
| `min_cards`, `max_cards` | How many cards to pick. Default: 0. |
| `validate` | Conditions, checked in order: `when` (must be true), `error_message`, and `error_type` (`invalid_card` or `invalid_action`, the default). |
| `params_schema` | Extra values the player gives with the action, as `{name: {...}}`. Each needs a `type` (`string`, `integer`, `boolean` or `option`) and can have `label`, `required` (default: `true`) and `default`. An `integer` can have `min` and `max`. An `option` needs `options`, a list of `{"value": ..., "label": ...}`. `validate` and `effects` read a value as `params.name`. The name `card_ids` is not allowed. |
| `counts_as_turn` | `false` leaves the action out of `max_turns`. Default: `true`. |

The effects are `move_cards`, `clear_pile`, `draw_cards`, `recycle_pile`, `deal_to_pile`, `set_var`, `add_player_tag`, `remove_player_tag`, `clear_all_player_tags`, `repeat_turn`, `set_turn`, `advance_turn`, `skip_turns`, `reverse_direction`, `request_choice` and `clear_choice`. An effect can have an `if` beside `do`, or be `{"if": ..., "then": [...], "else": [...]}`. The shipped configs are examples.

Arguments that hold a value, such as `value`, `player`, `count` and `where`, are expressions: `"player.id"` is the acting player and `"null"` is no value. Fixed text needs its own quotes inside, such as `"'red'"`. Names, such as `tag`, `pile` and `choice_id`, are plain text.

The console reports a mistake in the config when you host, and names the field or the place. The web page leaves a file that does not load out of its list. If your game is missing there, host it from the console to see why.

## Running Tests

From the repository root:

```bash
pip install -e ".[web,web-dev]"
pip install pytest
pytest
```

## What Is Not In Yet

Planned for Sprint 4:

- The `Taki` and `Super Taki` cards: playing a sequence of cards of one color in a single turn, and closing it.
- Stacking `+2` cards.
- The `King` and `+3` cards.
- A more polished interface: graphic design, animations, a console lobby that refreshes by itself, and "play again" from the web page.
- Hardening for the final submission.

## License

This project is licensed under the **MIT License** — Copyright (c) 2026 Technion Research & Development Foundation (TRDF). See [LICENSE](LICENSE) for details.
