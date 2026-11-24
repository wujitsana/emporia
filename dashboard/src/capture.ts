/**
 * Capture mode, for filming the dashboard (the demo video's kaleidoscope shot).
 *
 *   ?capture=1        no transitions or animations at all, the relay's host:port
 *                     hidden, a phone layout scaled so its smallest text is ≥ 13
 *                     CSS px, and faster refreshes so changes appear on cue.
 *   ?tint=green       start on a tint: green (the default; "amber",
 *                     and "default" mean green too), blue, red, orange,
 *                     purple or charcoal (pink and yellow were removed: they load green). Not saved: the next plain load is unchanged.
 *   ?theme=light|pastel|vivid|dark start on a theme.
 *   ?pastelControl=1|2|3|4  which control turns pastel on (see PastelControl); 1 is the default.
 *   t / T (hotkeys)   next tint / light → pastel → dark (vivid and pastel are their own toggles), instantly (no fade), so a capture
 *                     script can switch on the beat. Never while typing.
 *
 * Like every control here, it changes only what is shown.
 */
import { DEFAULT_TINT, TINTS, type Theme, type Tint } from "./themeConfig";

function params(): URLSearchParams {
  try {
    return new URLSearchParams(typeof window !== "undefined" ? window.location.search : "");
  } catch {
    return new URLSearchParams();
  }
}

export const CAPTURE = params().get("capture") === "1";

/** `?tint=green` → "tint-green"; `amber` / `default` (the old default) → green; anything else → null. */
export function tintFromParam(raw: string | null | undefined): Tint | null {
  const v = (raw ?? "").trim().toLowerCase().replace(/^tint-/, "");
  if (!v) return null;
  if (v === "amber" || v === "default") return DEFAULT_TINT;
  const t = `tint-${v}` as Tint;
  return (TINTS as readonly string[]).includes(t) ? t : null;
}

export function themeFromParam(raw: string | null | undefined): Theme | null {
  const v = (raw ?? "").trim().toLowerCase().replace(/^theme-/, "");
  return v === "light" ? "theme-light" : v === "dark" ? "theme-dark" : v === "vivid" ? "theme-vivid" : v === "pastel" ? "theme-pastel" : null;
}

/**
 * `?pastelControl=1|2|3|4`: which control turns pastel on (the user picks one, the others are then deleted):
 * 1 a circle under the vivid switch (default), 2 a three-way switch (off, vivid, pastel), 3 the mode circle cycles
 * light, pastel, dark, 4 a ring around the accent circle.
 */
export type PastelControl = 1 | 2 | 3 | 4;
export function pastelControlFromParam(raw: string | null | undefined): PastelControl {
  const n = Number((raw ?? "").trim());
  return n === 2 || n === 3 || n === 4 ? n : 1;
}
export const PARAM_PASTEL_CONTROL = pastelControlFromParam(params().get("pastelControl"));

export const PARAM_TINT = tintFromParam(params().get("tint"));
export const PARAM_THEME = themeFromParam(params().get("theme"));

/** A poll interval, shortened in capture mode so a quest tick or a reveal shows up on cue. */
export function poll(ms: number): number {
  return CAPTURE ? Math.min(ms, 3_000) : ms;
}
