// Page logic: host or join, lobby, a plain table for any game, and game over.
// All text from the server is set with textContent, never parsed as HTML.

const $ = (id) => document.getElementById(id);
const token = new URLSearchParams(location.search).get("token") ?? "";
const HEX_COLOUR = /^#[0-9A-Fa-f]{6}$/;
const RETRY_MS = 1000;

const handlers = new Map();
const lastMessages = {};
const selectedIds = new Set();

let socket = null;
let session = { connected: false, player_id: null };
let table = null; // last state, in the canonical shape
let gameOver = false;
let topCardIds = {}; // zone name -> top card id, to animate only new cards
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

// @v02-compat-start
function fromOldState(raw) {
  const card = ({ card_id, ...attributes }) => {
    const text = Object.values(attributes).join(" ") || card_id;
    const display = { corner_label: String(Object.values(attributes)[0] ?? card_id),
      center_symbol: "", short_label: text, label: text, accent_hex: "#1e1915", badge_pills: [] };
    return { card_id, attributes, display };
  };
  const hand = (raw.you?.hand ?? []).map(card);
  const pile = (raw.table?.cards ?? []).map(card);
  const top = raw.table?.top_card ? card(raw.table.top_card) : null;
  const myTurn = raw.phase === "PLAYING" && raw.you?.player_id === raw.active_player_id;
  const actions = !myTurn ? [] : [
    { action_type: "play", label: "Play", playable_card_ids: hand.map((c) => c.card_id),
      min_cards: 1, max_cards: hand.length, params_schema: {} },
    { action_type: "pass", label: "Pass", playable_card_ids: [],
      min_cards: 0, max_cards: 0, params_schema: {} },
  ];
  const last = raw.last_action;
  return {
    ...raw,
    you: { ...raw.you, hand, available_actions: actions },
    players: (raw.players ?? []).map((p) => ({ ...p, tags: p.has_passed ? ["passed"] : [] })),
    table: { cards: pile, top_card: top, count: pile.length },
    zones: { table_pile: { layout: "stack", count: pile.length, cards: pile, top_card: top } },
    public_state: { draw_pile_count: null, turn_direction: 1, fields: {} },
    pending_choice: null,
    last_action: last ? { ...last, cards: (last.cards ?? []).map(card), summary: "" } : null,
  };
}
// @v02-compat-end

// ---- Small helpers ----

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, onClick, className) {
  const node = el("button", className, text);
  node.type = "button";
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

const words = (name) => String(name).replaceAll("_", " ");
const capitalised = (name) => words(name).replace(/^./, (c) => c.toUpperCase());

function setAccent(node, colour) {
  if (HEX_COLOUR.test(colour ?? "")) node.style.setProperty("--card-accent", colour);
}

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

function closeChoice() {
  $("modal-choice").hidden = true;
  $("choice-banner").hidden = true;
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

// ---- Incoming messages ----

const builtIn = {
  SESSION_INFO(info) {
    session = info;
    setLed(info.connected);
    $("lobby-address").textContent = info.host ? `${info.host}:${info.port}` : "";
    selectedIds.clear();
    topCardIds = {};
    closeChoice();
    if (info.connected) {
      gameOver = false;
      table = null;
      $("overlay-game-over").hidden = true;
      hideError();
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
    table = isCanonicalState(raw) ? raw : fromOldState(raw);
    const held = new Set(table.you.hand.map((card) => card.card_id));
    for (const id of selectedIds) if (!held.has(id)) selectedIds.delete(id);
    showScreen("screen-table");
    drawTable();
  },

  ERROR(error) {
    showError(error.message ?? error.code ?? "Unknown error.");
  },

  GAME_OVER(result) {
    gameOver = true;
    hideError();
    closeChoice();
    if (table) drawActions();
    $("game-over-winner").textContent = result.winner_username ?? "No winner";
    $("game-over-reason").textContent = words(result.reason ?? "");
    $("overlay-game-over").hidden = false;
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

// ---- Drawing the table. Plain on purpose; easy to replace piece by piece. ----

function graphemes(text) {
  return Intl.Segmenter ? [...new Intl.Segmenter().segment(text)].length : [...text].length;
}

function renderCard(card, { playable = true, selected = false, onSelect, onQuickPlay } = {}) {
  const display = card.display ?? {};
  const corner = display.corner_label ?? card.card_id;
  const symbol = display.center_symbol ?? "";
  const pills = display.badge_pills ?? [];
  const node = button("", null, "card");
  node.dataset.cardId = card.card_id;
  node.title = display.label ?? card.card_id;
  node.setAttribute("aria-label", node.title);
  node.classList.toggle("unplayable", !playable);
  node.classList.toggle("selected", selected);
  node.classList.toggle("has-badge", pills.length > 0);
  setAccent(node, display.accent_hex);
  node.append(el("span", "card-corner", corner));
  node.append(el("span", "card-center", symbol || corner));
  for (const pill of pills) node.append(el("span", "card-badge", pill));
  if (symbol && symbol !== corner && graphemes(symbol) <= 2) {
    node.append(el("span", "card-corner-symbol", symbol));
  }
  if (!onSelect) node.disabled = true;
  else {
    node.setAttribute("aria-pressed", String(selected));
    node.addEventListener("click", () => onSelect(card, node));
    if (onQuickPlay) node.addEventListener("dblclick", () => onQuickPlay(card));
  }
  return node;
}

function renderZone(name, zone) {
  const layout = ["stack", "facedown", "fan", "grid"].includes(zone.layout) ? zone.layout : "grid";
  const node = el("div", `zone zone-${layout}`);
  node.dataset.zone = name;
  node.dataset.layout = zone.layout;
  let cards = zone.cards ?? [];
  if (layout === "stack") {
    const top = zone.top_card ?? cards.at(-1);
    cards = top ? [top] : [];
    if (top && topCardIds[name] !== top.card_id) node.classList.add("slap-down");
    topCardIds[name] = top?.card_id;
  }
  if (layout !== "facedown") node.append(...cards.map((card) => renderCard(card)));
  node.append(el("div", "zone-count", `${capitalised(name)}: ${zone.count ?? cards.length}`));
  return node;
}

function renderTags(container, tags) {
  for (const tag of tags ?? []) {
    const node = el("span", "", words(tag));
    node.dataset.tag = tag;
    container.append(node);
  }
}

function renderPublicState(container, publicState) {
  const items = [];
  if (publicState.draw_pile_count != null) {
    items.push(el("span", "", `Draw pile: ${publicState.draw_pile_count}`));
  }
  const direction = el("span", "",
    `Direction: ${publicState.turn_direction === -1 ? "\u2190" : "\u2192"}`);
  direction.dataset.direction = String(publicState.turn_direction);
  items.push(direction);
  for (const [name, value] of Object.entries(publicState.fields ?? {})) {
    if (value === null) continue;
    const item = el("span", "", `${capitalised(name)}: ${value}`);
    item.dataset.field = name;
    items.push(item);
  }
  container.replaceChildren(...items);
}

function paramInput(name, schema) {
  let input;
  if (schema.type === "option") {
    input = el("select");
    const blank = schema.required === false ? [{ value: "", label: "" }] : [];
    for (const option of [...blank, ...(schema.options ?? [])]) {
      const node = el("option", "", option.label);
      node.value = option.value;
      input.append(node);
    }
  } else {
    input = el("input");
    input.type = { integer: "number", boolean: "checkbox" }[schema.type] ?? "text";
    if (schema.min !== undefined) input.min = schema.min;
    if (schema.max !== undefined) input.max = schema.max;
  }
  if (schema.type === "boolean") input.checked = schema.default === true;
  else if (schema.default !== undefined) input.value = schema.default;
  input.dataset.param = name;
  return input;
}

function fits(action) {
  if (action.max_cards === 0) return true;
  const count = selectedIds.size;
  return count >= action.min_cards && count <= action.max_cards
    && [...selectedIds].every((id) => action.playable_card_ids.includes(id));
}

// `ids` are the cards to send, `inputs` the parameter fields of this action.
function perform(action, ids, inputs) {
  const payload = {};
  if (action.max_cards > 0 && ids.length) payload.card_ids = ids;
  for (const [name, schema] of Object.entries(action.params_schema ?? {})) {
    const input = inputs.get(name);
    if (schema.type === "boolean") {
      payload[name] = input.checked;
      continue;
    }
    const wrong = !input.checkValidity()
      || (schema.type === "integer" && input.value !== "" && !Number.isInteger(Number(input.value)));
    if (wrong || (input.value === "" && schema.required !== false)) {
      showError(`Enter a valid value for ${schema.label ?? name}.`);
      return;
    }
    if (input.value !== "") {
      payload[name] = schema.type === "integer" ? Number(input.value) : input.value;
    }
  }
  sendAction(action.action_type, payload);
}

// Returns the inputs per action type, so a double-click can use them too.
function renderActions(container, actions, ctx) {
  const allInputs = new Map();
  container.replaceChildren(...actions.map((action) => {
    const inputs = new Map();
    const control = button(action.label,
      () => perform(action, [...ctx.selectedIds], inputs));
    control.dataset.actionType = action.action_type;
    control.disabled = gameOver || !fits(action);
    allInputs.set(action.action_type, inputs);
    const params = Object.entries(action.params_schema ?? {});
    if (!params.length) return control;
    const group = el("div");
    for (const [name, schema] of params) {
      const label = el("label", "", `${schema.label ?? name} `);
      const input = paramInput(name, schema);
      input.disabled = gameOver;
      inputs.set(name, input);
      label.append(input);
      group.append(label);
    }
    group.append(control);
    return group;
  }));
  return allInputs;
}

let actionInputs = new Map();

function drawActions() {
  actionInputs = renderActions($("actions-bar"), table.you.available_actions,
    { selectedIds, send: sendAction, playerId: table.you.player_id });
}

// Updates the buttons in place, so typed parameters survive a card click.
function refreshButtons() {
  for (const control of $("actions-bar").querySelectorAll("button[data-action-type]")) {
    const action = table.you.available_actions
      .find((a) => a.action_type === control.dataset.actionType);
    control.disabled = gameOver || !fits(action);
  }
}

// The card element is not redrawn here, or a double-click would be lost.
function toggleCard(card, node) {
  if (gameOver) return;
  const selected = !selectedIds.delete(card.card_id);
  if (selected) selectedIds.add(card.card_id);
  node.classList.toggle("selected", selected);
  node.setAttribute("aria-pressed", String(selected));
  refreshButtons();
}

function quickPlay(card) {
  const action = table.you.available_actions
    .find((a) => a.max_cards === 1 && a.playable_card_ids.includes(card.card_id));
  if (action && !gameOver) {
    perform(action, [card.card_id], actionInputs.get(action.action_type));
  }
}

function drawChoice() {
  const choice = table.pending_choice;
  closeChoice();
  if (!choice || gameOver) return;
  if (choice.player_id !== table.you.player_id) {
    $("choice-banner").textContent =
      `Waiting for ${playerName(choice.player_id)}: ${choice.prompt}`;
    $("choice-banner").hidden = false;
    return;
  }
  $("choice-prompt").textContent = choice.prompt;
  $("choice-options").replaceChildren(...choice.options.map((option) => {
    const control = button(option.label,
      () => sendAction("choose", { choice_id: choice.choice_id, value: option.value }));
    control.dataset.choiceValue = option.value;
    setAccent(control, option.accent_hex);
    return control;
  }));
  $("modal-choice").hidden = false;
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
  try {
    await api("/api/disconnect");
  } catch (error) {
    showScreen("screen-start");
    showError(error.message);
  }
});

$("wire-toggle").addEventListener("click", () => {
  const drawer = $("drawer-wire");
  drawer.hidden = !drawer.hidden;
  $("wire-toggle").setAttribute("aria-expanded", String(!drawer.hidden));
  drawWire();
});

window.addEventListener("pagehide", () => {
  navigator.sendBeacon(`/api/shutdown?token=${encodeURIComponent(token)}`);
});

loadConfigs();
connect();
