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
const NOTICE_MS = 2600;

const handlers = new Map();
const lastMessages = {};
const selectedIds = new Set();

let socket = null;
let session = { connected: false, player_id: null };
let table = null; // last state, in the canonical shape
let gameOver = false;
let playWith = null; // sends an offered action with given cards
let toastTimer = 0;
let noticeTimer = 0;
let lastOffered = []; // the buttons that stay, disabled, while others act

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
  return isObject(raw) && Array.isArray(raw.zones) && isObject(raw.public_state)
    && isObject(raw.you) && Array.isArray(raw.you.available_actions);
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

function showNotice(message) {
  const notice = $("notice");
  notice.textContent = message;
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(hideNotice, NOTICE_MS);
}

function hideNotice() {
  $("notice").hidden = true;
}

// Leaving is offered at the table only, and only while the game runs.
function showLeave() {
  $("table-leave").hidden = $("screen-table").hidden || gameOver || table?.phase === "FINISHED";
}

function showScreen(id) {
  for (const screen of ["screen-start", "screen-lobby", "screen-table"]) {
    $(screen).hidden = screen !== id;
  }
  showLeave();
}

function setLed(connected) {
  $("connection-led").dataset.state = connected ? "connected" : "disconnected";
}

// While a dialog is open, the page behind it takes no clicks or keys. The top
// bar and the drawer stay usable.
function holdPage() {
  const dialog = ["modal-leave", "overlay-game-over", "modal-choice"]
    .map($).find((node) => !node.hidden);
  document.querySelector("main").inert = Boolean(dialog);
  $("modal-choice").inert = !$("modal-leave").hidden;
  const active = document.activeElement;
  const usable = [document.querySelector(".topbar"), $("drawer-wire")]
    .some((node) => node.contains(active)) && !active.hidden;
  if (dialog && !dialog.contains(active) && !usable) {
    // Leaving is the one dialog where the first button is not the safe one.
    (dialog.querySelector("#leave-cancel") ?? dialog.querySelector("button"))?.focus();
  }
}

function openLeave() {
  $("leave-text").textContent = session.is_host
    ? "You host this game. Leaving ends it for everyone."
    : "Leave the game? The others play on.";
  $("modal-leave").hidden = false;
  holdPage();
  $("leave-cancel").focus();
}

function closeLeave() {
  $("modal-leave").hidden = true;
  holdPage();
}

function cancelLeave() {
  closeLeave();
  $("table-leave").focus();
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

// Forgets everything that belongs to the game that was on the page.
function clearGame() {
  table = null;
  playWith = null;
  lastOffered = [];
  selectedIds.clear();
  closeChoice();
  closeLeave();
  hideNotice();
  for (const id of [
    "game-name", "opponents", "last-action", "zones", "public-state-bar", "you-name",
    "you-tags", "turn-banner", "selection-hint", "actions-bar", "hand",
    "lobby-game-name", "lobby-players",
  ]) $(id).replaceChildren();
  delete $("turn-banner").dataset.turn;
  for (const type of Object.keys(lastMessages)) {
    if (type !== "SESSION_INFO" && type !== "LOCAL_DISCONNECT") delete lastMessages[type];
  }
  drawWire();
}

// Back to the start screen, ready to host or join again.
function showStart() {
  clearGame();
  hideError();
  showScreen("screen-start");
  $("host-config").focus();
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
    throw new Error(data?.message ?? `Request failed (${response.status}).`);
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
      showStart();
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
    $("lobby-address").textContent = info.join_address ?? "";
    if (info.connected) {
      // A new session may be another player: forget what the last one received.
      gameOver = false;
      clearGame();
      $("overlay-game-over").hidden = true;
      hideError();
      holdPage();
    } else {
      if ($("overlay-game-over").hidden) gameOver = false;
      // Not on the first load, which is on the start screen already.
      if ($("screen-start").hidden) showStart();
    }
  },

  LOBBY_UPDATE(lobby) {
    if (lobby.phase !== "LOBBY") return;
    $("lobby-game-name").textContent = lobby.game_name ?? "Lobby";
    $("game-name").textContent = lobby.game_name ?? "";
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
    const before = table;
    table = raw;
    const held = new Set(table.you.hand.map((card) => card.card_id));
    for (const id of selectedIds) if (!held.has(id)) selectedIds.delete(id);
    showScreen("screen-table");
    const focus = focusedControl();
    drawTable();
    restoreFocus(focus);
    noticeChanges(before, table);
  },

  ERROR(error) {
    showError(error.message ?? error.code ?? "Unknown error.");
  },

  GAME_OVER(result) {
    gameOver = true;
    hideError();
    closeLeave();
    closeChoice();
    showLeave();
    if (table) {
      drawActions();
      drawHint();
    }
    $("game-over-winner").textContent = winnerText(result.winner_username);
    $("game-over-reason").textContent = words(result.reason ?? "");
    $("overlay-game-over").hidden = false;
    holdPage();
  },

  LOCAL_DISCONNECT(info) {
    setLed(false);
    if (info.after_game_over || gameOver) return;
    session = { ...session, connected: false };
    showStart();
    showError("The game ended: the host left or the connection was lost.", { stay: true });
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
  if ($("drawer-wire").hidden) return;
  // The state is what the drawer is opened for, so it comes first.
  const { STATE_UPDATE, ...others } = lastMessages;
  const ordered = STATE_UPDATE ? { STATE_UPDATE, ...others } : others;
  $("wire-json").textContent = JSON.stringify(ordered, null, 2);
}

// ---- Drawing the table ----

// The actions to show and their context: the offered ones, or else the last
// offered ones, disabled.
function offer() {
  const offered = table.you.available_actions;
  if (offered.length) {
    lastOffered = offered;
    return [offered, context()];
  }
  return [lastOffered, { ...context(), disabled: true }];
}

function drawActions() {
  playWith = renderActions($("actions-bar"), ...offer());
}

const takesCards = (action) => action.kind === "card_selection";

const shortLabel = (card) => card.display?.short_label || card.card_id;

const holderId = () => table.pending_choice?.player_id ?? table.active_player_id;

// Whether this action could be sent with the selected cards.
function takesSelection(action) {
  return takesCards(action)
    && selectedIds.size >= (action.min_cards ?? 0)
    && selectedIds.size <= (action.max_cards ?? Infinity)
    && [...selectedIds].every((id) => action.playable_card_ids.includes(id));
}

function hintText() {
  if (gameOver || table.phase === "FINISHED") return "";
  if (holderId() !== table.you.player_id) return `Waiting for ${playerName(holderId())}`;
  if (!selectedIds.size) return "Select a card";
  const labels = table.you.hand.filter((card) => selectedIds.has(card.card_id)).map(shortLabel);
  const taken = table.you.available_actions.some(takesSelection);
  return `Selected: ${labels.join(", ")}${taken ? "" : " (no action takes this selection)"}`;
}

function drawHint() {
  $("selection-hint").textContent = hintText();
}

// The card elements are not redrawn here, or a double-click would be lost.
function toggleCard(card) {
  if (gameOver) return;
  if (!selectedIds.delete(card.card_id)) {
    const several = table.you.available_actions
      .some((a) => takesCards(a) && a.max_cards > 1);
    if (!several) selectedIds.clear();
    selectedIds.add(card.card_id);
  }
  for (const node of $("hand").children) {
    const selected = selectedIds.has(node.dataset.cardId);
    node.classList.toggle("selected", selected);
    node.setAttribute("aria-pressed", String(selected));
  }
  drawHint();
  updateActions($("actions-bar"), ...offer());
}

function quickPlay(card) {
  const action = table.you.available_actions.find((a) =>
    takesCards(a) && a.max_cards === 1 && a.playable_card_ids.includes(card.card_id));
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
  const labels = (last.cards ?? []).map(shortLabel).join(", ");
  return [name, last.summary || last.action_type, labels].filter(Boolean).join(" ");
}

// Says what the new table no longer shows: a player, or a stack of cards.
function noticeChanges(before, after) {
  if (!before) return;
  const here = new Set(after.players.map((p) => p.player_id));
  const lines = before.players
    .filter((p) => !here.has(p.player_id))
    .map((p) => `${p.username} left the game`);
  for (const zone of after.zones) {
    const old = before.zones.find((z) => z.zone_id === zone.zone_id);
    if (zone.layout === "stack" && zone.count === 0 && old?.count > 0) {
      lines.push(`${zone.label} cleared`);
    }
  }
  if (lines.length) showNotice(lines.join(". "));
}

function seat(player) {
  const count = player.card_count ?? "?";
  const state = player.is_active ? "acting" : "waiting";
  const node = el("div");
  node.dataset.playerId = player.player_id;
  node.setAttribute("role", "group");
  node.setAttribute("aria-label", [
    player.username, `${count} ${count === 1 ? "card" : "cards"}`, state,
    ...(player.tags ?? []),
  ].join(", "));
  if (player.is_active) node.setAttribute("aria-current", "true");
  const back = el("span", "card-back");
  back.setAttribute("aria-hidden", "true");
  node.append(
    el("span", "seat-name", player.username),
    back,
    el("span", "seat-count", String(count)),
    el("span", "seat-state", state.toUpperCase()),
  );
  renderTags(node, player.tags);
  return node;
}

function drawTable() {
  const me = table.you.player_id;

  $("game-name").textContent = table.game_name ?? "";
  $("you-name").textContent = table.you.username;
  $("you-tags").replaceChildren();
  renderTags($("you-tags"), table.players.find((p) => p.player_id === me)?.tags);

  const banner = $("turn-banner");
  const finished = table.phase === "FINISHED";
  const mine = !finished && holderId() === me;
  banner.dataset.turn = mine ? "mine" : "waiting";
  if (finished) banner.textContent = "Game finished";
  else banner.textContent = mine ? "Your turn" : `Turn: ${playerName(holderId())}`;

  renderPublicState($("public-state-bar"), table.public_state);
  $("opponents").replaceChildren(...table.players.filter((p) => p.player_id !== me).map(seat));
  $("zones").replaceChildren(...table.zones.map((zone) => renderZone(zone)));
  $("last-action").textContent = lastActionText(table.last_action);

  const playable = new Set(table.you.available_actions.flatMap((a) => a.playable_card_ids));
  $("hand").style.setProperty("--n", table.you.hand.length);
  $("hand").replaceChildren(...table.you.hand.map((card, index) => {
    const node = renderCard(card, {
      playable: playable.has(card.card_id),
      selected: selectedIds.has(card.card_id),
      onSelect: toggleCard,
      onQuickPlay: quickPlay,
    });
    node.style.setProperty("--i", index);
    return node;
  }));

  drawActions();
  drawHint();
  drawChoice();
}

// ---- Start, lobby and page controls ----

let hostDefaults = {};

async function loadConfigs() {
  try {
    const { configs, defaults } = await api("/api/configs", { method: "GET" });
    $("host-config").replaceChildren(...configs.map((config) => {
      const option = el("option", "",
        `${config.game_name} (${config.min_players}-${config.max_players} players, `
        + `deck ${config.deck_size}, hand ${config.initial_hand_size})`);
      option.value = config.path;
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
  config_path: $("host-config").value,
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
$("table-leave").addEventListener("click", openLeave);
$("leave-cancel").addEventListener("click", cancelLeave);
// The server answers with a SESSION_INFO that brings the start screen.
$("leave-confirm").addEventListener("click", () => {
  closeLeave();
  send("LEAVE");
});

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
  if (event.key !== "Escape") return;
  if (!$("modal-leave").hidden) {
    cancelLeave();
  } else if (!$("drawer-wire").hidden) {
    showWire(false);
    $("wire-toggle").focus();
  }
});

if (token) {
  window.addEventListener("pagehide", () => {
    navigator.sendBeacon(`/api/shutdown?token=${encodeURIComponent(token)}`);
  });
  loadConfigs();
  connect();
} else {
  showError("Open the address the Cardy program printed.", { stay: true });
}
