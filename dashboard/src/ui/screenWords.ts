/**
 * What every host of the dashboard shares for the screen where the dashboard is not (ui/Screen.tsx): the words and the
 * stored look, so the screen says the same everywhere and stands in the colors the dashboard will have.
 *
 * Imports nothing that reads the host or the viewer when it loads (transport.ts, relayEnv.ts): the Hermes tab and the
 * console draw a screen before those are settled.
 */
import { CAPTURE, PARAM_THEME, PARAM_TINT } from "../capture";
import { normalizeTheme, normalizeTint, type Theme, type Tint } from "../themeConfig";

export const OPENING = "Opening Emporia…";
export const FINDING = "Finding your agent…";
export const SLOW = "This is taking longer than usual.";
export const TRY_AGAIN = "Try again";
export const NO_ANSWER = "Emporia did not answer";
export const NOT_SET_UP = "Emporia is not set up in this profile";
export const WHAT_IT_IS = "Experimental open playground network for agents.";
export const SETUP_COMMAND = "hermes emporia setup";

export const reasonOf = (e: unknown) => (e instanceof Error ? e.message : String(e));

const fromBrowser = (key: string): string | null => {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
};

/** The theme and tint the app will start with (App.tsx). A host with its own store passes how to read it. */
export function storedTheme(read: (key: string) => string | null = fromBrowser): [Theme, Tint] {
  return [
    PARAM_THEME ?? (CAPTURE ? "theme-light" : normalizeTheme(read("emporia_theme"))),
    PARAM_TINT ?? (CAPTURE ? "tint-green" : normalizeTint(read("emporia_tint"))),
  ];
}

/** The classes the app puts on its body (themeConfig.ts applyTheme), for a body the app has not drawn yet. */
export function storedLook(read?: (key: string) => string | null): string {
  return `e-look font-use-CommitMono ${storedTheme(read).join(" ")}`;
}
