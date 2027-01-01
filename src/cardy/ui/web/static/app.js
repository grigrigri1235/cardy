// Page logic: host or join, lobby, the table for any game, and game over.
// All text from the server is set with textContent, never parsed as HTML.

import {
  renderActions, renderChoice, renderPublicState, renderTags, updateActions,
} from "./renderers/actions.js";
import { renderCard } from "./renderers/cards.js";
import { renderZone } from "./renderers/zones.js";

const $ = (id) => document.getElementById(id);
const token = new URLSearchParams(location.search).get("token") ?? "";
const RETRY_MS = 1000;

const handlers = new Map();
const lastMessages = {};
const selectedIds = new Set();

let socket = null;
let session = { connected: false, player_id: null };
let table = null; // last state, in the canonical shape
let gameOver = false;
let playWith = null; // sends an offered action with given cards
let toastTimer = 0;

export function registerMessageHandler(type, fn) {
  const entry = { fn };
  if (!handlers.has(type)) handlers.set(type, []);
  handlers.get(type).push(entry);
  return () => {
    const list = handlers.get(type);
    const index = list.indexOf(entry);
    if (index >= 0) list.splice(index, 1);
  };
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

export function isCanonicalState(raw) {
  return isObject(raw) && isObject(raw.zones) && isObject(raw.public_state);
}

// ---- Small helpers ----

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const words = (name) => String(name).replaceAll("_", " ");

function showError(message, { stay = false } = {}) {
  const toast = $("error-toast");
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  if (!stay) toastTimer = setTimeout(hideError, 6000);
}

function hideError() {
  $("error-toast").hidden = true;
}

function showScreen(id) {
  for (const screen of ["screen-start", "screen-lobby", "screen-table"]) {
    $(screen).hidden = screen !== id;
  }
}

function setLed(connected) {
  $("connection-led").dataset.state = connected ? "connected" : "disconnected";
}

// While a dialog is open, the page behind it takes no clicks or keys. The top
// bar and the drawer stay usable.
function holdPage() {
  const dialog = ["overlay-game-over", "modal-choice"].map($).find((node) => !node.hidden);
  document.querySelector("main").inert = Boolean(dialog);
  if (dialog && !dialog.contains(document.activeElement)
      && !$("drawer-wire").contains(document.activeElement)) {
    dialog.querySelector("button")?.focus();
  }
}

const context = () => ({
  selectedIds,
  send: sendAction,
  playerId: table?.you.player_id,
  disabled: gameOver,
  invalid: showError,
});

function drawChoice() {
  renderChoice(table, context());
  holdPage();
}

function closeChoice() {
  renderChoice(null, context());
  holdPage();
}

function playerName(id) {
  return table?.players?.find((p) => p.player_id === id)?.username ?? id ?? "Someone";
}

// ---- Talking to the local web server ----

async function api(path, { method = "POST", body } = {}) {
  const options = { method, headers: { "X-Cardy-Token": token } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(data?.error?.message ?? `Request failed (${response.status}).`);
  }
  return data;
}

function send(type, payload = {}) {
  if (socket?.readyState !== WebSocket.OPEN) {
    showError("Not connected to the Cardy program.");
    return;
  }
  hideError();
  socket.send(JSON.stringify({ type, payload }));
}

const sendAction = (action_type, payload = {}) => send("ACTION", { action_type, payload });

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/ws?token=${encodeURIComponent(token)}`);
  socket.addEventListener("message", (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (isObject(message) && typeof message.type === "string") receive(message);
  });
  socket.addEventListener("close", (event) => {
    setLed(false);
    const refused = event.code === 4401 || event.code === 4403;
    // Only report the first loss, not every failed retry.
    if (!gameOver && (refused || session.connected || $("screen-start").hidden)) {
      session = { connected: false, player_id: null };
      closeChoice();
      showScreen("screen-start");
      showError(refused
        ? "The Cardy program refused this page. Open the address it printed."
        : "Lost the connection to the Cardy program.", { stay: true });
    }
    if (!refused) setTimeout(connect, RETRY_MS);
  });
}

// One name, several names, or none.
function winnerText(winner) {
  const names = [winner ?? []].flat().filter(Boolean);
  if (names.length === 0) return "No winner";
  return names.length === 1 ? `Winner: ${names[0]}` : `Winners: ${names.join(", ")}`;
}

// ---- Incoming messages ----

const builtIn = {
  SESSION_INFO(info) {
    session = info;
    setLed(info.connected);
    $("lobby-address").textContent = info.host ? `${info.host}:${info.port}` : "";
    selectedIds.clear();
    closeChoice();
    if (info.connected) {
      // A new session may be another player: forget what the last one received.
      for (const type of Object.keys(lastMessages)) {
        if (type !== "SESSION_INFO") delete lastMessages[type];
      }
      drawWire();
      gameOver = false;
      table = null;
      $("overlay-game-over").hidden = true;
      hideError();
      holdPage();
    } else {
      if ($("overlay-game-over").hidden) gameOver = false;
      showScreen("screen-start");
    }
  },

  LOBBY_UPDATE(lobby) {
    if (lobby.phase !== "LOBBY") return;
    $("lobby-game-name").textContent = lobby.game_name ?? "Lobby";
    $("lobby-players").replaceChildren(...lobby.players.map((player) => {
      const notes = [player.is_host && "host", player.player_id === session.player_id && "you"]
        .filter(Boolean).join(", ");
      const item = el("li", "", notes ? `${player.username} (${notes})` : player.username);
      item.dataset.playerId = player.player_id;
      return item;
    }));
    $("lobby-start").disabled =
      lobby.host_id !== session.player_id || lobby.players.length < lobby.min_players;
    showScreen("screen-lobby");
  },

  STATE_UPDATE(raw) {
    if (!isCanonicalState(raw)) {
      showError("The server sent a table that this page cannot read.");
      return;
    }
    table = raw;
    const held = new Set(table.you.hand.map((card) => card.card_id));
    for (const id of selectedIds) if (!held.has(id)) selectedIds.delete(id);
    showScreen("screen-table");
    const focus = focusedControl();
    drawTable();
    restoreFocus(focus);
  },

  ERROR(error) {
    showError(error.message ?? error.code ?? "Unknown error.");
  },

  GAME_OVER(result) {
    gameOver = true;
    hideError();
    closeChoice();
    if (table) drawActions();
    $("game-over-winner").textContent = winnerText(result.winner_username);
    $("game-over-reason").textContent = words(result.reason ?? "");
    $("overlay-game-over").hidden = false;
    holdPage();
  },

  LOCAL_DISCONNECT(info) {
    setLed(false);
    if (info.after_game_over || gameOver) return;
    session = { ...session, connected: false };
    closeChoice();
    showScreen("screen-start");
    showError(info.reason || "Lost the connection to the game server.", { stay: true });
  },
};

function receive(message) {
  const { type, payload = {} } = message;
  lastMessages[type] = message;
  drawWire();
  if (Object.hasOwn(builtIn, type)) builtIn[type](payload);
  for (const { fn } of [...(handlers.get(type) ?? [])]) {
    try {
      fn(payload, message);
    } catch (error) {
      console.error(error);
    }
  }
}

function drawWire() {
  if (!$("drawer-wire").hidden) $("wire-json").textContent = JSON.stringify(lastMessages, null, 2);
}

// ---- Drawing the table ----

function drawActions() {
  playWith = renderActions($("actions-bar"), table.you.available_actions, context());
}

// The card element is not redrawn here, or a double-click would be lost.
function toggleCard(card, node) {
  if (gameOver) return;
  const selected = !selectedIds.delete(card.card_id);
  if (selected) selectedIds.add(card.card_id);
  node.classList.toggle("selected", selected);
  node.setAttribute("aria-pressed", String(selected));
  updateActions($("actions-bar"), table.you.available_actions, context());
}

function quickPlay(card) {
  const action = table.you.available_actions
    .find((a) => a.max_cards === 1 && a.playable_card_ids.includes(card.card_id));
  if (action) playWith(action.action_type, [card.card_id]);
}

// Redrawing removes the focused element. These put the keyboard back where it was.
function focusedControl() {
  const node = document.activeElement;
  if ($("hand").contains(node)) {
    return { cardId: node.dataset.cardId, index: [...$("hand").children].indexOf(node) };
  }
  if ($("actions-bar").contains(node)) {
    return { action: node.closest("form")?.dataset.action, param: node.dataset.param, index: 0 };
  }
  if ($("modal-choice").contains(node)) return { index: 0 };
  return null;
}

function restoreFocus(focus) {
  if (!focus || $("screen-table").contains(document.activeElement)) return;
  const cards = [...$("hand").children];
  let target = cards.find((card) => card.dataset.cardId === focus.cardId);
  if (focus.action !== undefined) {
    const form = [...$("actions-bar").children].find((f) => f.dataset.action === focus.action);
    target = [...(form?.elements ?? [])].find((c) => c.dataset.param === focus.param);
  }
  if (!target || target.disabled) target = cards[Math.min(focus.index, cards.length - 1)];
  target?.focus();
}

function lastActionText(last) {
  if (!last) return "";
  const name = last.username || playerName(last.player_id);
  const text = last.summary || `${name} ${last.action_type}`;
  const labels = (last.cards ?? []).map((c) => c.display?.short_label || c.card_id);
  return labels.length ? `${text} (${labels.join(", ")})` : text;
}

function drawTable() {
  const me = table.you.player_id;
  const holder = table.pending_choice?.player_id ?? table.active_player_id;

  const banner = $("turn-banner");
  if (table.phase === "FINISHED") banner.textContent = "Game finished";
  else banner.textContent = holder === me ? "Your turn" : `${playerName(holder)}'s turn`;
  renderTags(banner, table.players.find((p) => p.player_id === me)?.tags);

  renderPublicState($("public-state-bar"), table.public_state);

  $("opponents").replaceChildren(...table.players.filter((p) => p.player_id !== me).map((p) => {
    const node = el("div");
    node.dataset.playerId = p.player_id;
    if (p.is_active) node.setAttribute("aria-current", "true");
    node.append(el("div", "", p.username), el("div", "", `${p.card_count} card(s)`));
    renderTags(node, p.tags);
    return node;
  }));

  $("zones").replaceChildren(
    ...Object.entries(table.zones).map(([name, zone]) => renderZone(name, zone)));

  $("last-action").textContent = lastActionText(table.last_action);

  const playable = new Set(table.you.available_actions.flatMap((a) => a.playable_card_ids));
  $("hand").replaceChildren(...table.you.hand.map((card) => renderCard(card, {
    playable: playable.has(card.card_id),
    selected: selectedIds.has(card.card_id),
    onSelect: toggleCard,
    onQuickPlay: quickPlay,
  })));

  drawActions();
  drawChoice();
}

// ---- Start, lobby and page controls ----

let hostDefaults = {};

async function loadConfigs() {
  try {
    const { configs, defaults } = await api("/api/configs", { method: "GET" });
    $("host-config").replaceChildren(...configs.map((config) => {
      const option = el("option", "",
        `${config.game_name} (${config.name}, ${config.min_players}-${config.max_players} players)`);
      option.value = config.name;
      return option;
    }));
    hostDefaults = { bind_host: defaults.bind_host, bind_port: defaults.bind_port };
    $("join-host").value = defaults.join_host ?? defaults.bind_host ?? "";
    if (defaults.bind_port) $("join-port").value = defaults.bind_port;
  } catch (error) {
    showError(error.message, { stay: true });
  }
}

function onSubmit(formId, buttonId, path, body) {
  $(formId).addEventListener("submit", async (event) => {
    event.preventDefault();
    hideError();
    $(buttonId).disabled = true;
    try {
      await api(path, { body: body() }); // The screen follows the WebSocket messages.
    } catch (error) {
      showError(error.message);
    } finally {
      $(buttonId).disabled = false;
    }
  });
}

onSubmit("host-form", "host-submit", "/api/host", () => ({
  config: $("host-config").value,
  username: $("host-username").value.trim(),
  ...hostDefaults,
}));

onSubmit("join-form", "join-submit", "/api/join", () => ({
  host: $("join-host").value.trim(),
  port: Number($("join-port").value),
  username: $("join-username").value.trim(),
}));

$("lobby-start").addEventListener("click", () => send("START_GAME"));
$("lobby-leave").addEventListener("click", () => send("LEAVE"));
$("error-toast").addEventListener("click", hideError);

$("game-over-close").addEventListener("click", async () => {
  $("overlay-game-over").hidden = true;
  holdPage();
  try {
    await api("/api/disconnect");
  } catch (error) {
    showScreen("screen-start");
    showError(error.message);
  }
});

function showWire(open) {
  $("drawer-wire").hidden = !open;
  $("wire-toggle").setAttribute("aria-expanded", String(open));
  drawWire();
}

$("wire-toggle").addEventListener("click", () => showWire($("drawer-wire").hidden));

window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || $("drawer-wire").hidden) return;
  showWire(false);
  $("wire-toggle").focus();
});

window.addEventListener("pagehide", () => {
  navigator.sendBeacon(`/api/shutdown?token=${encodeURIComponent(token)}`);
});

loadConfigs();
connect();
