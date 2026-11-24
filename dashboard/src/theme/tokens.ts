/**
 * The one source of the theme's colors. The tints, their companions, the four ramps (light, pastel, vivid, deep =
 * the dark theme) and the pins that override a ramp are written here once. Three things read them:
 *
 * - `emitCss.ts` writes the CSS (`theme.generated.css`, `npm run build:theme`);
 * - `lightPalette` / `pastelPalette` / `vividPalette` / `deepPalette` compute the same colors as numbers, for the contrast
 *   tests, the badges and the theme control's circles;
 * - the agent pictures (`avatars.ts`) take the companions.
 *
 * - pastel: a colored page and panel per tint (PASTEL_PAGES) and black for everything written or drawn on them; a
 *   fourth theme beside light, vivid and dark.
 *
 * The ramps are OKLCH relative to the tint: `oklch(from <tint> L calc(c * C) h)`.
 *
 * - light: white with a breath of the tint, near-black ink. Charcoal, green and cream keep pinned pages (below).
 * - vivid: the tint is the background, ink is the tint's deep dark (white on blue, crimson and purple), the
 *   panel a step darker (lighter for orange and charcoal). Green is exact: bg #2ae13f, flat panel, ink #001b00;
 *   cream too (VIVID_PINS): bg gold #f5c518, panel #e5b508, ink #241b00.
 * - deep: the demo video's all-dark-green screens in OKLCH relative to the tint, green pinned to the video's
 *   colors with #2ae13f as the accent. The accent as text is the tint's light companion.
 */
import { type Gamut, type RGB, hexToRgb, mixOver, relativeOklch } from "../badges/color.ts";

/**
 * Cream, the seventh tint (the user's pick, 11-24): gold is the tint, `page` the light page, `pastel` and `panel` the
 * pastel page and panel, `ink` the dark brown on gold (the vivid ink, the light chip's ink). The agent pictures
 * (`avatars.ts`) read this same table; avatars.py keeps its own copy of the values.
 */
export const CREAM = { gold: "#f5c518", ink: "#241b00", page: "#feffef", pastel: "#f2e49a", panel: "#e2d48a" } as const;

/** Green is the default tint (the no-tint fallback) and the first in the cycle. */
export const TINTS = [
  "tint-green",
  "tint-blue",
  "tint-red",
  "tint-orange",
  "tint-purple",
  "tint-charcoal",
  "tint-cream",
] as const;
export type Tint = (typeof TINTS)[number];

export const TINT_COLORS: Record<Tint, string> = {
  "tint-green": "#2ae13f",
  "tint-blue": "#0047ff",
  "tint-red": "#b00331",
  "tint-orange": "#ff7a12",
  "tint-purple": "#7d3c98",
  "tint-charcoal": "#888888",
  "tint-cream": CREAM.gold,
};

export interface Companions { light: string; deep: string }

/**
 * Each tint with a light and a deep companion, used by the themes (the dark theme's accent is the light
 * companion, the light theme's accent the deep one; dark green is pinned to the video's green as players show
 * it, #2ae13f), the agent pictures (their shades and accents) and the chat sender names.
 */
export const COMPANIONS: Record<Tint, Companions> = {
  "tint-green": { light: "#72e072", deep: "#006c00" },
  "tint-blue": { light: "#69cdff", deep: "#005e8b" },
  "tint-red": { light: "#ffbeff", deep: "#7d0022" },
  "tint-orange": { light: "#ffad33", deep: "#5f3a22" },
  "tint-purple": { light: "#dc97fb", deep: "#431655" },
  "tint-charcoal": { light: "#b7b7b7", deep: "#555555" },
  "tint-cream": { light: CREAM.pastel, deep: "#6b5a24" },
};

/** Tints whose vivid and dark ink is white (the tint is too dark for a dark ink). */
export const WHITE_INK: readonly Tint[] = ["tint-blue", "tint-red", "tint-purple"];
/** Tints whose vivid panel is the tint lightened (a mix with white), not darkened. */
export const LIGHT_PANEL: readonly Tint[] = ["tint-orange", "tint-charcoal"];
export const LIGHT_PANEL_WHITE = 0.2;
/** Tints whose vivid ink and panel are exact colors, not the ramp's (cream; green is pinned in its own rules). */
export const VIVID_PINS: Partial<Record<Tint, { ink: string; panel: string }>> = {
  "tint-cream": { ink: CREAM.ink, panel: "#e5b508" },
};

/** A lightness, and the share of the tint's chroma kept. */
export type Step = readonly [l: number, c: number];

/** The light ramp. */
export const LIGHT: Record<"canvas" | "panel" | "footer" | "border" | "ink" | "shadow", Step> = {
  canvas: [0.97, 0.1],
  panel: [0.92, 0.18],
  footer: [0.86, 0.22],
  border: [0.84, 0.28],
  ink: [0.18, 0.4],
  shadow: [0.7, 0.28],
};
/** The look's hairline in light is a step darker than the kit's (the kit keeps the panel step). */
export const LIGHT_HAIRLINE: Step = [0.88, 0.22];

/** The deep ramp (the dark theme). */
export const DEEP: Record<"canvas" | "panel" | "border" | "ink" | "shadow", Step> = {
  canvas: [0.192, 0.243],
  panel: [0.253, 0.243],
  border: [0.366, 0.328],
  ink: [0.962, 0.243],
  shadow: [0.15, 0.243],
};
/** The share of the border (and of the tint's light companion) the dark theme's hairline and focus ring keep. */
export const DEEP_HAIRLINE = 0.6;

/** The vivid ramp: the ink is the deep canvas step; the panel is the tint a step darker. */
export const VIVID = {
  ink: DEEP.canvas,
  panelDarker: 0.082,
  panelChroma: 0.91,
  panelWhite: 80,
  hairline: 35,
} as const;

/** A chip or caption band is the tint at least this light (the look's `--anim-fill`). */
export const FILL_L = 0.86;

/** The line (brackets, rules, ticks) is graphics only: its lightness clears 3:1 on the canvas in every tint. */
export const LINE_L = { light: 0.58, dark: 0.72 } as const;

/** The selected-row wash: light lays this share of the fill over the canvas, vivid this share of the ink; dark's wash is the panel. */
export const WASH = { light: 0.45, vivid: 0.12, vividCharcoal: 0.3 } as const;

/**
 * Pins: a tint whose light page is not the ramp's (charcoal is gray, not near-white; green keeps the page it had
 * before its tint moved to #2ae13f, #39ff44's ramp, the user's call 11-20). `hairline` is what the look draws where
 * the kit's `subdued` differs.
 */
export interface LightPin {
  bg: string; panel: string; footer: string; border: string; subdued: string; hairline: string;
  buttonForeground?: string; shadow?: string;
}
export const LIGHT_PINS: Partial<Record<Tint, LightPin>> = {
  "tint-green": { bg: "#ebfaea", panel: "#d2eed0", footer: "#bbdcb9", border: "#aed8ab", subdued: "#d2eed0", hairline: "#c1e2bf",
    buttonForeground: "#bbdcb9", shadow: "#83ab80" },
  "tint-charcoal": { bg: "#ececec", panel: "#e0e0e0", footer: "#d4d4d4", border: "#b8b8b8", subdued: "#c8c8c8", hairline: "#c8c8c8" },
  "tint-cream": { bg: CREAM.page, panel: "#f3f2d6", footer: "#e8e5bd", border: "#d8d2a0", subdued: "#f3f2d6", hairline: "#e6e2b8",
    buttonForeground: "#e8e5bd", shadow: "#b9b27a" },
};
export const LIGHT_NEUTRAL: Partial<Record<Tint, { bg: string; panel: string }>> = Object.fromEntries(
  Object.entries(LIGHT_PINS).map(([t, p]) => [t, { bg: p.bg, panel: p.panel }]),
);

/** Green in the dark theme and in vivid: the demo video's exact colors. */
export const DEEP_GREEN = { bg: "#001b00", panel: "#0b2a0b", border: "#1d4a1d", text: "#d8ffd8", accent: "#2ae13f", shadow: "#000f00" } as const;
export const VIVID_GREEN = { ink: "#001b00", panel: "#2ae13f", fill: "#26cd39" } as const;
export const WHITE_HEX = "#fff";

export interface Palette {
  bg: RGB;
  panel: RGB;
  border: RGB;
  /** Body text. */
  text: RGB;
  /** The accent used as text, focus rings, icons. */
  accent: RGB;
  /** A chip: its fill and the ink on it. */
  fill: RGB;
  fillInk: RGB;
}

const WHITE: RGB = [1, 1, 1];
const hex = hexToRgb;
const same = (x: number) => x;
const rel = (t: string, [l, c]: Step, gamut: Gamut) => relativeOklch(t, l, (x) => x * c, gamut);

/** The light theme's soft fill: the tint at least this light. Most tints' fill, and every tint's selected-row wash. */
export const lightSoftFill = (tint: Tint, gamut: Gamut = "css"): RGB => relativeOklch(TINT_COLORS[tint], (l) => Math.max(l, FILL_L), same, gamut);
/** A tint whose soft fill renders off-color takes its light companion instead (purple's renders pink: the user's call 11-24, lavender). */
export const LIGHT_FILL_PINS: Partial<Record<Tint, string>> = { "tint-purple": COMPANIONS["tint-purple"].light, "tint-cream": CREAM.gold };
/** A tint whose chip ink on the light page is an exact color, not the ramp's ink (cream: the dark brown on gold). */
export const LIGHT_INK_PINS: Partial<Record<Tint, string>> = { "tint-cream": CREAM.ink };

export function lightPalette(tint: Tint, gamut: Gamut = "css"): Palette {
  const t = TINT_COLORS[tint];
  const pin = LIGHT_PINS[tint];
  const pinned = (h: string) => relativeOklch(h, same, same, gamut);
  const text = rel(t, LIGHT.ink, gamut);
  return {
    bg: pin ? pinned(pin.bg) : rel(t, LIGHT.canvas, gamut),
    panel: pin ? pinned(pin.panel) : rel(t, LIGHT.panel, gamut),
    border: pin ? pinned(pin.border) : rel(t, LIGHT.border, gamut),
    text,
    accent: hex(COMPANIONS[tint].deep),
    fill: LIGHT_FILL_PINS[tint] ? hex(LIGHT_FILL_PINS[tint]) : lightSoftFill(tint, gamut),
    fillInk: LIGHT_INK_PINS[tint] ? hex(LIGHT_INK_PINS[tint]) : text,
  };
}

/**
 * The pastel table (the user's colors, 11-24): each tint's page and panel, a colored light theme darker than light
 * (the page is about the depth of the logo's field, mint for green). The only literal colors pastel adds.
 */
export const PASTEL_PAGES: Record<Tint, { bg: string; panel: string }> = {
  "tint-green": { bg: "#b9f5c3", panel: "#a7e5b1" },
  "tint-blue": { bg: "#69cdff", panel: "#58bdee" },
  "tint-red": { bg: "#ffbeff", panel: "#eeaeee" },
  "tint-orange": { bg: "#ffad33", panel: "#ee9d16" },
  "tint-purple": { bg: "#dc97fb", panel: "#cc87ea" },
  "tint-charcoal": { bg: "#e3e3e3", panel: "#d3d3d3" },
  "tint-cream": { bg: CREAM.pastel, panel: CREAM.panel },
};
/** Everything written on pastel is black, like the logo: text, heads, labels, bar ink, frames, lines, chat names. */
export const PASTEL_INK = "#000000";
/** Shares of black laid over the page (the hairline) and over the panel (the footer). */
export const PASTEL_SHARE = { hairline: 35, footer: 12 } as const;

/**
 * Pastel (the user's look, 11-24): each tint's page and panel from the table, and black for the rest. Label chips, bars
 * and the active tab are filled with the tint's panel color, in black with a thin black frame, like the logo's black
 * on mint. No bright fills, no companions: the only colors are PASTEL_PAGES and black.
 */
export function pastelPalette(tint: Tint): Palette {
  const bg = hex(PASTEL_PAGES[tint].bg), panel = hex(PASTEL_PAGES[tint].panel), ink = hex(PASTEL_INK);
  return { bg, panel, border: ink, text: ink, accent: ink, fill: panel, fillInk: ink };
}

export function vividPalette(tint: Tint, gamut: Gamut = "css"): Palette {
  const t = TINT_COLORS[tint];
  const bg = hex(t);
  const green = tint === "tint-green";
  const pin = VIVID_PINS[tint];
  const ink = green ? hex(VIVID_GREEN.ink) : pin ? hex(pin.ink) : WHITE_INK.includes(tint) ? WHITE : rel(t, VIVID.ink, gamut);
  const panel = green ? hex(VIVID_GREEN.panel)
    : pin ? hex(pin.panel)
    : LIGHT_PANEL.includes(tint) ? mixOver(WHITE, LIGHT_PANEL_WHITE, bg)
    : relativeOklch(t, (l) => l - VIVID.panelDarker, (c) => c * VIVID.panelChroma, gamut);
  // Chips are ink-filled with the tint written on them: no tint-on-tint text. Green, like the video's green
  // screens, has no ink-filled bars: its chip is a soft wash with the ink on it.
  if (green) return { bg, panel, border: ink, text: ink, accent: ink, fill: hex(VIVID_GREEN.fill), fillInk: ink };
  return { bg, panel, border: ink, text: ink, accent: ink, fill: ink, fillInk: bg };
}

export function deepPalette(tint: Tint, gamut: Gamut = "css"): Palette {
  const t = TINT_COLORS[tint];
  if (tint === "tint-green") {
    const bg = hex(DEEP_GREEN.bg);
    return { bg, panel: hex(DEEP_GREEN.panel), border: hex(DEEP_GREEN.border), text: hex(DEEP_GREEN.text), accent: hex(DEEP_GREEN.accent), fill: hex(t), fillInk: bg };
  }
  const bg = rel(t, DEEP.canvas, gamut);
  return {
    bg,
    panel: rel(t, DEEP.panel, gamut),
    border: rel(t, DEEP.border, gamut),
    text: rel(t, DEEP.ink, gamut),
    accent: hex(COMPANIONS[tint].light),
    fill: hex(t),
    fillInk: WHITE_INK.includes(tint) ? WHITE : bg,
  };
}

export const rgbHex = (rgb: RGB) => "#" + rgb.map((x) => Math.round(x * 255).toString(16).padStart(2, "0")).join("");
