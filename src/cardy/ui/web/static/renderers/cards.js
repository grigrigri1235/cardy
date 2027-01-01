// Draws one card from the `display` data the server sends. It knows no game.
// All text is set with textContent, never parsed as HTML.

const HEX_COLOUR = /^#[0-9A-Fa-f]{6}$/;
// Brightest text that still reads well on the parchment card face.
const MAX_INK_LUMINANCE = 0.12;

// Server values as text; anything that is not a plain value counts as missing.
function asText(value) {
  return ["string", "number", "boolean"].includes(typeof value) ? String(value).trim() : "";
}

function graphemes(text) {
  return Intl.Segmenter ? [...new Intl.Segmenter().segment(text)].length : [...text].length;
}

function span(className, text) {
  const node = document.createElement("span");
  node.className = className;
  node.textContent = text;
  return node;
}

// A label with its small symbol under it; `symbol` may be empty.
function cornerMark(className, label, symbol) {
  const node = span(className, "");
  node.append(span("card-corner-label", label));
  if (symbol) node.append(span("card-corner-symbol", symbol));
  return node;
}

function luminance(channels) {
  const [r, g, b] = channels.map((c) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// The accent, darkened as far as needed to be readable as text.
function readable(hex) {
  let channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  while (luminance(channels) > MAX_INK_LUMINANCE) {
    channels = channels.map((c) => Math.floor(c * 0.9));
  }
  return `rgb(${channels.join(", ")})`;
}

// Longer text gets a smaller type size.
function sizeClass(text) {
  const length = graphemes(text);
  if (length > 7) return " is-xlong";
  return length > 3 ? " is-long" : "";
}

// `onSelect(card, node)` and `onQuickPlay(card)` are left to the caller, which also
// updates `.selected` and decides whether a double-click may send the card.
// Without `onSelect` the card is for show only.
export function renderCard(card, { playable = true, selected = false, onSelect, onQuickPlay } = {}) {
  const display = card?.display ?? {};
  const values = Object.values(card?.attributes ?? {}).map(asText).filter(Boolean);
  const id = asText(card?.card_id);
  const corner = asText(display.corner_label) || values[0] || id || "?";
  const symbol = asText(display.center_symbol);
  const name = asText(display.label) || asText(display.short_label) || values.join(" ") || corner;
  const pills = (Array.isArray(display.badge_pills) ? display.badge_pills : [])
    .map(asText).filter(Boolean);

  const node = document.createElement("button");
  node.type = "button";
  node.className = "card";
  node.dataset.cardId = id;
  node.title = name;
  node.setAttribute("aria-label", [name, ...pills].join(", "));
  node.classList.toggle("unplayable", !playable);
  node.classList.toggle("selected", selected);
  node.classList.toggle("has-badge", pills.length > 0);

  const accent = display.accent_hex;
  if (typeof accent === "string" && HEX_COLOUR.test(accent)) {
    node.style.setProperty("--card-accent", accent);
    node.style.setProperty("--card-ink", readable(accent));
  }

  const center = symbol || corner;
  const small = symbol !== corner && graphemes(symbol) <= 2 ? symbol : "";
  node.append(cornerMark("card-corner", corner, small),
    span(`card-center${sizeClass(center)}`, center));
  for (const pill of pills) node.append(span("card-badge", pill));
  node.append(cornerMark("card-corner is-bottom", corner, small));

  if (!onSelect) {
    node.disabled = true;
  } else {
    node.setAttribute("aria-pressed", String(selected));
    node.addEventListener("click", () => onSelect(card, node));
    if (onQuickPlay) node.addEventListener("dblclick", () => onQuickPlay(card));
  }
  return node;
}
