/**
 * The colors a badge meets, per style, theme and tint, computed the way the CSS does.
 *
 * - Ink is `currentColor`: the theme's text color where the badge sits (`--theme-text`).
 * - The accent is `--e-badge-accent` (badges.css), derived from `--tint` like the
 *   look's accent-as-text (`--theme-focused-foreground`, dashboard.css § 30): dark
 *   enough on the light canvas, light enough on the dark one, for every tint. Since
 *   ui-v2 the look is the only style and badges.css points the accent at that token;
 *   the retromod ramps stay here as history, and are no longer checked.
 * - The surfaces are what a badge can sit on: the canvas, a panel (`--theme-background-modal`)
 *   and the selected-row wash.
 * - Vivid and deep (the dark theme) come from ../theme/tokens.ts, the table the CSS is generated from.
 *
 * The tests check ink and accent against every surface at ≥ 3:1 (WCAG non-text contrast),
 * for all four themes and all six tints, under both gamut treatments.
 */

import { DEFAULT_TINT, TINT_LABELS } from "../theme/themes.ts";
import { COMPANIONS, PASTEL_INK, TINT_COLORS, TINTS, WASH, deepPalette, lightPalette, lightSoftFill, pastelPalette, vividPalette, type Tint } from "../theme/tokens.ts";
import { type Gamut, type RGB, hexToRgb, mixOver } from "./color.ts";

export type StyleName = "animatic";
export type ThemeName = "light" | "pastel" | "vivid" | "dark";

/** The tint the dashboard falls back to when none is set (green, the default). */
export const DEFAULT_TINT_HEX = TINT_COLORS[DEFAULT_TINT];

/** The accent, exactly as badges.css writes it. Kept here so the test can hold the CSS to it. */
const LIGHT_ACCENT = "var(--tint-deep, #006c00)";
export const ACCENT_CSS: Record<ThemeName, string> = {
  light: LIGHT_ACCENT,
  pastel: PASTEL_INK,
  vivid: "oklch(from var(--tint, #2ae13f) 0.192 calc(c * 0.243) h)",
  dark: "var(--tint-light, #2ae13f)",
};

export function accentFor(theme: ThemeName, tint: Tint, gamut: Gamut = "css"): RGB {
  if (theme === "vivid") return vividPalette(tint, gamut).accent;
  if (theme === "dark") return deepPalette(tint, gamut).accent;
  if (theme === "pastel") return pastelPalette(tint).accent;
  return hexToRgb(COMPANIONS[tint].deep);
}

export interface Surface { name: string; rgb: RGB }

export interface ThemeColors {
  style: StyleName;
  theme: ThemeName;
  tint: Tint;
  label: string;
  tintHex: string;
  ink: RGB;
  accent: RGB;
  surfaces: Surface[];
  /** The fill chips and caption bars use, and the ink on it (for `mono` badges). */
  fill: { bg: RGB; ink: RGB };
}

export function themeColors(style: StyleName, theme: ThemeName, tint: Tint, gamut: Gamut = "css"): ThemeColors {
  const hex = TINT_COLORS[tint] || DEFAULT_TINT_HEX;
  const base = { style, theme, tint, label: TINT_LABELS[tint], tintHex: hex };
  if (theme === "pastel") {
    const p = pastelPalette(tint);
    return { ...base, accent: p.accent, ink: p.text, fill: { bg: p.fill, ink: p.fillInk }, surfaces: [
      { name: "canvas", rgb: p.bg }, { name: "panel", rgb: p.panel }, { name: "wash", rgb: mixOver(p.text, WASH.vivid, p.bg) }] };   // pastel: the ink at 12 %
  }
  if (theme === "light") {
    const p = lightPalette(tint, gamut);
    return { ...base, accent: p.accent, ink: p.text, fill: { bg: p.fill, ink: p.fillInk }, surfaces: [
      { name: "canvas", rgb: p.bg }, { name: "panel", rgb: p.panel }, { name: "wash", rgb: mixOver(lightSoftFill(tint, gamut), WASH.light, p.bg) }] };
  }
  const p = theme === "vivid" ? vividPalette(tint, gamut) : deepPalette(tint, gamut);
  return { ...base, accent: p.accent, ink: p.text, fill: { bg: p.fill, ink: p.fillInk }, surfaces: [
    { name: "canvas", rgb: p.bg }, { name: "panel", rgb: p.panel },
    { name: "wash", rgb: theme === "vivid" ? (tint === "tint-charcoal" ? mixOver([1, 1, 1], WASH.vividCharcoal, p.bg) : mixOver(p.text, WASH.vivid, p.bg)) : p.panel }] };   // vivid: the ink at 12 %; dark: the panel
}

/** Every combination the dashboard can show: its one style × 4 themes × 6 tints. */
export function allThemes(gamut: Gamut = "css"): ThemeColors[] {
  const out: ThemeColors[] = [];
  for (const theme of ["light", "pastel", "vivid", "dark"] as const) {
    for (const tint of TINTS) out.push(themeColors("animatic", theme, tint, gamut));
  }
  return out;
}
