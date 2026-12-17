/**
 * The result card's looks: the dashboard's own colors for every theme and tint, as plain hex, for `emporia card --look`
 * (emporia/brand.py reads them from src/emporia/data/card_looks.json, which `npm run build:theme` writes from here; a
 * test holds the committed file to this). A look is named `<theme>-<tint>`, e.g. `pastel-green` or `dark-blue`.
 */
import { THEMES, type Theme } from "./themes.ts";
import { deepPalette, lightPalette, pastelPalette, rgbHex, TINTS, vividPalette, type Palette, type Tint } from "./tokens.ts";

/** The look a card takes when none is named: the logo's black on mint. */
export const DEFAULT_LOOK = "pastel-green";

const PALETTES: Record<Theme, (tint: Tint) => Palette> = {
  "theme-light": lightPalette,
  "theme-pastel": pastelPalette,
  "theme-vivid": vividPalette,
  "theme-dark": deepPalette,
};

/** `theme-pastel` + `tint-green` → `pastel-green`. */
export const lookName = (theme: Theme, tint: Tint): string => `${theme.slice(6)}-${tint.slice(5)}`;

export type CardLook = { bg: string; panel: string; line: string; ink: string; accent: string };

/** Every look, keyed by name, in a fixed order. */
export function cardLooks(): Record<string, CardLook> {
  const out: Record<string, CardLook> = {};
  for (const theme of THEMES) {
    for (const tint of TINTS) {
      const p = PALETTES[theme](tint);
      out[lookName(theme, tint)] = { bg: rgbHex(p.bg), panel: rgbHex(p.panel), line: rgbHex(p.border), ink: rgbHex(p.text), accent: rgbHex(p.accent) };
    }
  }
  return out;
}

/** The text of card_looks.json. */
export const cardLooksJson = (): string => JSON.stringify({ default: DEFAULT_LOOK, looks: cardLooks() }, null, 1) + "\n";
