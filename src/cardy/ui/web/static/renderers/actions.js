// Draws what the server offers: actions, their inputs, a pending choice, the
// public state and player tags. It knows no game. All text is set as text.
// `ctx` is {selectedIds, send(action_type, payload), playerId}, and optionally
// `disabled` (nothing may be sent) and `invalid(message)` (a bad input).

const HEX_COLOUR = /^#[0-9A-Fa-f]{6}$/;
let shownChoice = ""; // what the open choice window holds, so it is not rebuilt

function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

// A `simple` action takes no cards, so the selection does not matter to it.
function fits(action, selectedIds) {
  if (action.kind !== "card_selection") return true;
  const count = selectedIds.size;
  return count >= action.min_cards && count <= action.max_cards
    && [...selectedIds].every((id) => action.playable_card_ids.includes(id));
}

function paramInput(name, schema) {
  let input;
  if (schema.type === "option") {
    input = el("select");
    const blank = schema.required === false ? [{ value: "", label: "" }] : [];
    for (const option of [...blank, ...(schema.options ?? [])]) {
      const node = el("option", option.label);
      node.value = option.value;
      input.append(node);
    }
  } else {
    input = el("input");
    input.type = { integer: "number", boolean: "checkbox" }[schema.type] ?? "text";
    if (schema.min !== undefined) input.min = schema.min;
    if (schema.max !== undefined) input.max = schema.max;
    input.autocomplete = "off";
  }
  if (schema.type === "boolean") input.checked = schema.default === true;
  else if (schema.default !== undefined && schema.default !== null) input.value = schema.default;
  input.dataset.param = name;
  return input;
}

// Sends the action with the selected cards, or with `ids`, and its inputs.
function perform(action, ctx, inputs, ids = [...ctx.selectedIds]) {
  const entries = [];
  if (action.kind === "card_selection" && ids.length) entries.push(["card_ids", ids]);
  for (const [name, schema] of Object.entries(action.params_schema ?? {})) {
    const input = inputs.get(name);
    if (schema.type === "boolean") {
      entries.push([name, input.checked]);
      continue;
    }
    const empty = input.value === "";
    const wrong = !input.checkValidity()
      || (schema.type === "integer" && !empty && !Number.isInteger(Number(input.value)));
    if (wrong || (empty && schema.required !== false)) {
      ctx.invalid?.(`Enter a valid value for ${schema.label ?? name}.`);
      input.focus();
      input.scrollIntoView({ block: "center" }); // clear of the error message
      return;
    }
    if (!empty) {
      entries.push([name, schema.type === "integer" ? Number(input.value) : input.value]);
    }
  }
  ctx.send(action.action_type, Object.fromEntries(entries));
}

// Enables each button to match the selection, without touching the inputs.
export function updateActions(container, actions, ctx) {
  for (const control of container.querySelectorAll("button[data-action-type]")) {
    const action = actions.find((a) => a.action_type === control.dataset.actionType);
    control.disabled = Boolean(ctx.disabled) || !action || !fits(action, ctx.selectedIds);
  }
}

// What was typed or picked, so that a redraw does not lose it.
function typedValues(container) {
  const values = new Map();
  for (const input of container.querySelectorAll("[data-param]")) {
    const key = JSON.stringify([input.closest("form").dataset.action, input.dataset.param]);
    values.set(key, input.type === "checkbox" ? input.checked : input.value);
  }
  return values;
}

// Returns `play(actionType, cardIds)`, which sends an action with given cards.
export function renderActions(container, actions, ctx) {
  const typed = typedValues(container);
  const allInputs = new Map();
  container.replaceChildren(...actions.map((action) => {
    const inputs = new Map();
    allInputs.set(action.action_type, inputs);
    const control = el("button", action.label);
    control.type = "submit";
    control.dataset.actionType = action.action_type;
    control.dataset.style = action.style;
    // A form, so that Enter in an input sends the action.
    const form = el("form");
    form.noValidate = true;
    form.dataset.action = action.action_type;
    for (const [name, schema] of Object.entries(action.params_schema ?? {})) {
      const label = el("label", `${schema.label ?? name} `);
      const input = paramInput(name, schema);
      const before = typed.get(JSON.stringify([action.action_type, name]));
      if (input.type === "checkbox") input.checked = before ?? input.checked;
      else if (before !== undefined) input.value = before;
      input.disabled = Boolean(ctx.disabled);
      inputs.set(name, input);
      label.append(input);
      form.append(label);
    }
    form.append(control);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!control.disabled) perform(action, ctx, inputs);
    });
    return form;
  }));
  updateActions(container, actions, ctx);
  return (actionType, cardIds) => {
    const action = actions.find((a) => a.action_type === actionType);
    if (action && !ctx.disabled) perform(action, ctx, allInputs.get(actionType), cardIds);
  };
}

// Opens the choice window for the chooser and a waiting line for everyone else.
// A null state, or one without a choice, closes both. Nothing else closes them.
export function renderChoice(state, ctx) {
  const modal = document.getElementById("modal-choice");
  const banner = document.getElementById("choice-banner");
  const choice = ctx.disabled ? null : state?.pending_choice;
  const mine = Boolean(choice) && choice.player_id === ctx.playerId;
  modal.hidden = !mine;
  banner.hidden = !choice || mine;
  if (choice && !mine) {
    const name = state.players.find((p) => p.player_id === choice.player_id)?.username
      ?? choice.player_id;
    banner.textContent = `Waiting for ${name}: ${choice.prompt}`;
  }
  const key = mine ? JSON.stringify(choice) : "";
  if (key === shownChoice) return;
  shownChoice = key;
  if (!mine) return;
  document.getElementById("choice-prompt").textContent = choice.prompt;
  document.getElementById("choice-options").replaceChildren(...choice.options.map((option) => {
    const control = el("button", option.label);
    control.type = "button";
    control.dataset.choiceValue = option.value;
    if (HEX_COLOUR.test(option.accent_hex ?? "")) {
      control.style.setProperty("--card-accent", option.accent_hex);
    }
    control.addEventListener("click",
      () => ctx.send("choose", { choice_id: choice.choice_id, value: option.value }));
    return control;
  }));
}

export function renderPublicState(container, publicState) {
  const items = [];
  if (publicState.draw_pile_count != null) {
    items.push(el("span", `Draw pile: ${publicState.draw_pile_count}`));
  }
  const back = publicState.turn_direction === -1;
  const direction = el("span", `Direction: ${back ? "\u2190" : "\u2192"}`);
  direction.dataset.direction = back ? "-1" : "1";
  direction.title = back ? "Turns go backwards" : "Turns go forwards";
  items.push(direction);
  for (const { key, label, value } of publicState.fields) {
    if (value === null) continue;
    const item = el("span", `${label}: ${value}`);
    item.dataset.field = key;
    items.push(item);
  }
  container.replaceChildren(...items);
}

export function renderTags(container, tags) {
  for (const tag of tags ?? []) {
    const node = el("span", tag);
    node.dataset.tag = tag;
    container.append(node);
  }
}
