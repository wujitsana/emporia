/**
 * The one source of the theme's colors. The tints, their companions, the four ramps (light, pastel, vivid, deep =
 * the dark theme) and the pins that override a ramp are written here once. Three things read them:
 *
 * - `emitCss.ts` writes the CSS (`theme.generated.css`, `npm run build:theme`);
 * - `lightPalette` / `pastelPalette` / `vividPalette` / `deepPalette` compute the same colors as numbers, for the contrast
 *   tests, the badges and the theme control's circles;
 * - the agent pictures (`avatars.ts`) take the companions.
 *
 * - pastel: a colored page and panel per tint (PASTEL_PAGES) with the vivid accents (the bright tint for bars, chips and frames, the vivid
 *   text on them) and the deep companion for heads; a fourth theme beside light, vivid and dark.
 *
 * The ramps are OKLCH relative to the tint: `oklch(from <tint> L calc(c * C) h)`.
 *
 * - light: white with a breath of the tint, near-black ink. Charcoal and green keep pinned pages (below).
 * - vivid: the tint is the background, ink is the tint's deep dark (white on blue, crimson and purple), the
 *   panel a step darker (lighter for orange and charcoal). Green is exact: bg #2ae13f, flat panel, ink #001b00.
 * - deep: the demo video's all-dark-green screens in OKLCH relative to the tint, green pinned to the video's
 *   colors with #2ae13f as the accent. The accent as text is the tint's light companion.
 */
import { type Gamut, type RGB, contrast, hexToRgb, mixOver, relativeOklch } from "../badges/color.ts";

/** Green is the default tint (the no-tint fallback) and the first in the cycle. */
export const TINTS = [
  "tint-green",
  "tint-blue",
  "tint-red",
  "tint-orange",
  "tint-purple",
  "tint-charcoal",
] as const;
export type Tint = (typeof TINTS)[number];

export const TINT_COLORS: Record<Tint, string> = {
  "tint-green": "#2ae13f",
  "tint-blue": "#0047ff",
  "tint-red": "#b00331",
  "tint-orange": "#ff7a12",
  "tint-purple": "#7d3c98",
  "tint-charcoal": "#888888",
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
};

/** Tints whose vivid and dark ink is white (the tint is too dark for a dark ink). */
export const WHITE_INK: readonly Tint[] = ["tint-blue", "tint-red", "tint-purple"];
/** Tints whose vivid panel is the tint lightened (a mix with white), not darkened. */
export const LIGHT_PANEL: readonly Tint[] = ["tint-orange", "tint-charcoal"];
export const LIGHT_PANEL_WHITE = 0.2;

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
const rgbEq = (a: RGB, b: RGB) => a.every((x, i) => Math.abs(x - b[i]) < 1e-6);
const same = (x: number) => x;
const rel = (t: string, [l, c]: Step, gamut: Gamut) => relativeOklch(t, l, (x) => x * c, gamut);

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
    fill: relativeOklch(t, (l) => Math.max(l, FILL_L), same, gamut),
    fillInk: text,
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
};
/** Body text on pastel, and the fallback where a companion misses 4.5:1 (heads, chat names). */
export const PASTEL_INK = "#111111";
/** Shares of the frame color laid over the page (the hairline) and over the panel (the footer). */
export const PASTEL_SHARE = { hairline: 35, footer: 12 } as const;

/**
 * Pastel: each tint's page and panel from the table, the vivid accents. Bars, chips, the active tab and the wash are
 * the bright tint, with the vivid theme's text on them. The frame (borders, lines) is the bright tint where it
 * reaches 3:1 on the page and the panel, else the deep companion. Heads (the accent as text) are the deep companion
 * where it reaches 4.5:1 on both, else the pastel ink.
 */
export function pastelPalette(tint: Tint, gamut: Gamut = "css"): Palette {
  const bg = hex(PASTEL_PAGES[tint].bg), panel = hex(PASTEL_PAGES[tint].panel);
  const bright = hex(TINT_COLORS[tint]), deep = hex(COMPANIONS[tint].deep), ink = hex(PASTEL_INK);
  const reaches = (c: RGB, min: number) => contrast(c, bg) >= min && contrast(c, panel) >= min;
  return {
    bg, panel, border: reaches(bright, 3) ? bright : deep, text: ink, accent: reaches(deep, 4.5) ? deep : ink,
    fill: bright, fillInk: vividPalette(tint, gamut).text,
  };
}

/** The tints whose frame is the deep companion on pastel (the bright tint is under 3:1). */
export const PASTEL_DEEP_LINE: readonly Tint[] = TINTS.filter((t) => rgbEq(pastelPalette(t).border, hexToRgb(COMPANIONS[t].deep)));
/** The tints whose heads are the deep companion (the rest are the pastel ink). */
export const PASTEL_DEEP_HEAD: readonly Tint[] = TINTS.filter((t) => rgbEq(pastelPalette(t).accent, hexToRgb(COMPANIONS[t].deep)));

export function vividPalette(tint: Tint, gamut: Gamut = "css"): Palette {
  const t = TINT_COLORS[tint];
  const bg = hex(t);
  const green = tint === "tint-green";
  const ink = green ? hex(VIVID_GREEN.ink) : WHITE_INK.includes(tint) ? WHITE : rel(t, VIVID.ink, gamut);
  const panel = green ? hex(VIVID_GREEN.panel)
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
