// Draws one table zone from its `layout`. It knows no game.

import { renderCard } from "./cards.js";

const LAYOUTS = ["stack", "facedown", "fan", "grid"];
const topCardIds = new Map(); // zone id -> top card id, so only a new card moves

function div(className, text) {
  const node = document.createElement("div");
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// A card edge showing from under the top card. Decoration only.
function underCard() {
  const node = div("pile-under");
  node.setAttribute("aria-hidden", "true");
  return node;
}

export function renderZone(zone) {
  const layout = LAYOUTS.includes(zone.layout) ? zone.layout : "grid";
  const node = div(`zone zone-${layout}`);
  node.dataset.zone = zone.zone_id;
  node.dataset.layout = String(zone.layout);

  // A face-down pile shows only its back, even if a card was sent.
  const faceDown = layout === "facedown";
  const top = faceDown ? null : zone.top_card;
  const pile = div("pile");
  if (top) {
    if (layout === "stack") {
      // One card under the top one for two cards, two from three on.
      for (let n = 1; n < Math.min(zone.count, 3); n += 1) pile.append(underCard());
      if (topCardIds.get(zone.zone_id) !== top.card_id) node.classList.add("slap-down");
    }
    pile.append(renderCard(top));
  } else if (!faceDown || zone.count === 0) {
    pile.append(div("pile-empty", "Empty"));
  }
  topCardIds.set(zone.zone_id, top?.card_id);

  node.append(div("zone-count", `${zone.label} [${zone.count}]`), pile);
  return node;
}
