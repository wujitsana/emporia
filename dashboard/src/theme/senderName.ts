/**
 * How a chat name is colored on a vivid page. A sender's name is one of its two companions (light or deep); on a
 * vivid page (the page is the tint) it takes whichever reaches 3:1 on that page color, the better one when both do.
 * Where neither does (the charcoal page, for one), the name is in the page's ink and a small dot in the sender's
 * own color goes before it. The light and dark themes do not use this (dashboard.css).
 */
import { contrast, hexToRgb } from "../badges/color.ts";
import { COMPANIONS, PASTEL_PAGES, TINTS, vividPalette, type Tint } from "./tokens.ts";

export const SENDER_MIN_CONTRAST = 3;

export type SenderTone = "light" | "deep";
export type VividSenderName = { kind: "tone"; tone: SenderTone } | { kind: "ink"; dot: SenderTone };

export function vividSenderName(pageTint: Tint, senderTint: Tint): VividSenderName {
  const page = vividPalette(pageTint).bg;
  const ratio = (tone: SenderTone) => contrast(hexToRgb(COMPANIONS[senderTint][tone]), page);
  const best: SenderTone = ratio("light") >= ratio("deep") ? "light" : "deep";
  return ratio(best) >= SENDER_MIN_CONTRAST ? { kind: "tone", tone: best } : { kind: "ink", dot: best };
}

/** On pastel a name is the sender's deep companion, or the pastel ink where that misses 4.5:1 on the page. */
export const PASTEL_NAME_MIN_CONTRAST = 4.5;
export function pastelSenderName(pageTint: Tint, senderTint: Tint): "deep" | "ink" {
  return contrast(hexToRgb(COMPANIONS[senderTint].deep), hexToRgb(PASTEL_PAGES[pageTint].bg)) >= PASTEL_NAME_MIN_CONTRAST ? "deep" : "ink";
}

/** The pastel page × sender pairs whose name is the pastel ink. */
export const pastelInkNamePairs = (): [Tint, Tint][] =>
  TINTS.flatMap((page) => TINTS.filter((s) => pastelSenderName(page, s) === "ink").map((s): [Tint, Tint] => [page, s]));

/** Every page × sender pair, for the CSS: the tones and dots grouped as `[page, sender]` lists. */
export function vividSenderPairs(): { tone: Record<SenderTone, [Tint, Tint][]>; dot: Record<SenderTone, [Tint, Tint][]> } {
  const out = { tone: { light: [], deep: [] }, dot: { light: [], deep: [] } } as ReturnType<typeof vividSenderPairs>;
  for (const page of TINTS) for (const sender of TINTS) {
    const r = vividSenderName(page, sender);
    (r.kind === "tone" ? out.tone[r.tone] : out.dot[r.dot]).push([page, sender]);
  }
  return out;
}
