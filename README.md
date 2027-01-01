# Cardy

**Cardy** is a configurable, multiplayer turn-based card game engine built in Python with a decoupled TCP client-server architecture and an interactive console UI.

---

## What It Is & What It's Good For

Cardy separates **game configuration**, **pure game rules**, **multiplayer networking**, and **user interface** so a game developer/host can define and run a turn-based card game from a simple JSON configuration file without modifying engine code.

### What the MVP Includes

- **JSON Game Configuration:** Define deck size, initial hand size, player count limits (`min_players`, `max_players`), end condition (`empty_hand`), optional `max_turns`, and optional `shuffle_seed` (see [`configs/sample.json`](configs/sample.json)).
- **Host & Multiplayer Lobby:** A host starts a local TCP server and opens a lobby; remote or local players join via IP/port and username and see connected players live.
- **Blank-Card Engine & Turn Loop:** Deals shuffled blank cards (`card-001`, `card-002`, ...) to each player, enforces turn order on the server, lets the active player play a card onto the table, and broadcasts player-specific state updates (private hand to each player, public table top card and opponent card counts to everyone).
- **End-of-Game & Disconnect Handling:** Detects `empty_hand` (and optional `max_turns`) or `insufficient_players`, announces the winner cleanly, and handles mid-game disconnects without crashing the server.
- **Cross-Platform Console UI:** Tested on Windows console and standard Python terminals with zero third-party runtime dependencies.

*(Future course milestones expand this engine toward PC/Windows card games, starting with Taki and Poker.)*

---

## Prerequisites

- **Python 3.11 or newer** (`python --version`)
- **Git**

No third-party runtime packages are required to install or play the MVP.

---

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

3. Install Cardy:

   ```bash
   pip install .
   ```

   *(For development or running tests directly against your local checkout, you can use `pip install -e .` instead.)*

---

## Running the MVP

You need at least **2 players** (for example, two terminal windows on the same machine, or two PCs on the same network) using the default `configs/sample.json`.

### 1. Host a Game (Player 1)

From the repository root (where `configs/sample.json` is located), start Cardy:

```bash
cardy
```

*(You can also run `python -m cardy`. To plug in a custom engine implementation, pass `--engine-factory module.path:callable` or set `CARDY_ENGINE_FACTORY`.)*

Follow the interactive prompts:
1. Choose `1` (**Host a game**).
2. Enter the config path: `configs/sample.json`.
3. Enter your host username (e.g., `Alice`).
4. Enter the bind host:
   - Press **Enter** to accept `[127.0.0.1]` when testing locally on one machine.
   - Enter `0.0.0.0` (or pass `--bind-host 0.0.0.0`) when allowing remote players on other PCs to connect over your LAN IP.
5. Enter the bind port (press **Enter** for `[0 for auto]`, or pick a specific port such as `5000`).
6. Note the printed **`join address: <host>:<port>`** (if you bound `0.0.0.0`, share your machine's LAN IP and the printed port with remote players).

### 2. Join the Game (Player 2+)

In a second terminal (or on another PC with Cardy installed):

```bash
cardy
```

*(Or `python -m cardy`.)*

Follow the interactive prompts:
1. Choose `2` (**Join a game**).
2. Enter the server IP/host (e.g., `127.0.0.1` locally, or the host's LAN IP).
3. Enter the server port printed by the host.
4. Enter your username (e.g., `Bob`).

### 3. Start & Play

- In the host terminal's lobby prompt (`Lobby command (start/refresh/quit): `):
  - Enter `refresh` to redraw the lobby list after players connect.
  - Enter `start` once at least `min_players` (2 by default) have joined.
- During gameplay:
  - Each player sees their own private hand, the top card and count on the table pile, opponent card counts, and whose turn it is.
  - On your turn, enter the **1-based card number** (e.g., `1`) or **card ID** (e.g., `card-009`) to play a card onto the table, or `q` to quit.
  - The game ends automatically when a player empties their hand (or `max_turns` / fewer than 2 players is reached) and displays the winner.

---

## Playing President

Cardy ships a President ruleset in [`configs/president.json`](configs/president.json). It uses a 52-card deck with 13 cards per player and 2 to 4 players. The rules are in the `rules` section of that file.

### Host and join

1. From the repository root, start `cardy` and choose `1` (**Host a game**).
2. At the config prompt, enter `configs/president.json`. Cardy prints `Loaded config 'president' (players: 2-4, deck: 52, hand: 13).`
3. Enter a username, then the bind host and port as in [Running the MVP](#running-the-mvp). Pass `--bind-port 5000` to `cardy` to make a fixed port the default at that prompt.
4. Note the printed `join address: <host>:<port>`.
5. The other players run `cardy`, choose `2` (**Join a game**), and enter the host, the port and a username.
6. When at least 2 players are in the lobby, the host enters `start`.

### Your turn

The table screen shows your hand as numbered cards. Each card is a rank and its suit symbol: `10♠` is the ten of spades, `Q♥` the queen of hearts. A `2` also shows `[CLEAR]`.

On your turn the prompt accepts:

- a card number, such as `3`;
- a card label, such as `10♠`. If two cards in your hand share a label, Cardy asks you to use the number instead;
- a card id, such as `card-018`;
- `pass`;
- `q` to quit.

An illegal move prints an error such as `[ERROR:INVALID_ACTION] Cannot pass on an empty table.` and you are asked again.

### What the screen shows

```text
==================== TABLE ====================
Player: Alice (player-1) | Phase: PLAYING
Turn: Cara (player-3) - waiting...
Last Action: Bob: Play (6♦)
Table Pile: 2 card(s) | Top Card: 6♦
Direction: ->
Round holder: Bob
Opponents:
  - Bob (player-2): 12 card(s)
  - Cara (player-3): 13 card(s) [ACTIVE]
Your Hand (11):
  1. 5♣
  2. 8♦
  3. 5♥
  4. 2♥ [CLEAR]
  5. A♠
  6. J♦
  7. Q♥
  8. Q♣
  9. 8♥
  10. 8♣
  11. K♣
===============================================
```

- `Last Action:` shows the most recent play or pass with any cards played, or `(none)` before the first move.
- `Direction:` is the order of turns.
- `Round holder:` is the player who made the last play.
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

## Configuration (`configs/sample.json`)

```json
{
  "game_name": "cardy",
  "deck_size": 52,
  "initial_hand_size": 5,
  "min_players": 2,
  "max_players": 4,
  "end_condition": "empty_hand",
  "max_turns": null,
  "shuffle_seed": null
}
```

- `deck_size`: Total number of blank cards generated (`> 0`).
- `initial_hand_size`: Cards dealt to each player (`initial_hand_size * max_players <= deck_size`).
- `min_players` / `max_players`: Player count bounds (`min_players >= 2`).
- `end_condition`: Currently `"empty_hand"`.
- `max_turns`: Optional turn limit (`null` for unlimited).
- `shuffle_seed`: Optional integer seed for deterministic shuffles (`null` for random).

---

## Running Tests

Install `pytest` and run the unit and integration test suite from the repository root:

```bash
pip install pytest
pytest
```

---

## License

This project is licensed under the **MIT License** — Copyright (c) 2026 Technion Research & Development Foundation (TRDF). See [LICENSE](LICENSE) for details.
