// Draws one table zone from its `layout`. It knows no game.

import { renderCard } from "./cards.js";

const LAYOUTS = ["stack", "facedown", "fan", "grid"];
const topCardIds = new Map(); // zone name -> top card id, so only a new card moves

function title(name) {
  return String(name).replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
}

export function renderZone(name, zone) {
  const layout = LAYOUTS.includes(zone?.layout) ? zone.layout : "grid";
  const node = document.createElement("div");
  node.className = `zone zone-${layout}`;
  node.dataset.zone = name;
  node.dataset.layout = String(zone?.layout ?? layout);

  let cards = Array.isArray(zone?.cards) ? zone.cards : [];
  const count = Number.isInteger(zone?.count) ? zone.count : cards.length;
  if (layout === "stack") {
    const top = zone?.top_card ?? cards.at(-1);
    cards = top ? [top] : [];
    if (top && topCardIds.get(name) !== top.card_id) node.classList.add("slap-down");
    topCardIds.set(name, top?.card_id);
  }
  // A face-down pile shows only its back, even if cards were sent.
  if (layout === "facedown") cards = [];
  node.classList.toggle("is-empty", layout === "facedown" ? count === 0 : cards.length === 0);
  const drawn = cards.map((card) => renderCard(card));
  if (layout === "fan" || layout === "grid") {
    // Their own row, so the fan scrolls and the grid wraps without the count.
    const row = document.createElement("div");
    row.className = "zone-row";
    row.append(...drawn);
    node.append(row);
  } else {
    node.append(...drawn);
  }

  const label = document.createElement("div");
  label.className = "zone-count";
  label.textContent = `${title(name)}: ${count}`;
  node.append(label);
  return node;
}
