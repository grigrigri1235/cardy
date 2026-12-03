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

*(Future course milestones expand this engine toward custom game parts such as dice/boards, mobile clients, and cloud-hosted sessions.)*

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

From the repository root (where `configs/sample.json` is located), start Cardy with the built-in core engine factory:

```bash
python -m cardy --engine-factory cardy.engine.adapter:make_engine
```

*(Alternatively, set `CARDY_ENGINE_FACTORY=cardy.engine.adapter:make_engine` and run `python -m cardy`.)*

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
python -m cardy
```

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
