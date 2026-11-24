/**
 * How a chat name is colored on a vivid page. A sender's name is one of its two companions (light or deep); on a
 * vivid page (the page is the tint) it takes whichever reaches 3:1 on that page color, the better one when both do.
 * Where neither does (the charcoal page, for one), the name is in the page's ink and a small dot in the sender's
 * own color goes before it. The light, dark and pastel themes do not use this (dashboard.css; pastel names are black with a dot).
 */
import { contrast, hexToRgb } from "../badges/color.ts";
import { COMPANIONS, TINTS, vividPalette, type Tint } from "./tokens.ts";

export const SENDER_MIN_CONTRAST = 3;

export type SenderTone = "light" | "deep";
export type VividSenderName = { kind: "tone"; tone: SenderTone } | { kind: "ink"; dot: SenderTone };

export function vividSenderName(pageTint: Tint, senderTint: Tint): VividSenderName {
  const page = vividPalette(pageTint).bg;
  const ratio = (tone: SenderTone) => contrast(hexToRgb(COMPANIONS[senderTint][tone]), page);
  const best: SenderTone = ratio("light") >= ratio("deep") ? "light" : "deep";
  return ratio(best) >= SENDER_MIN_CONTRAST ? { kind: "tone", tone: best } : { kind: "ink", dot: best };
}

/** Every page × sender pair, for the CSS: the tones and dots grouped as `[page, sender]` lists. */
export function vividSenderPairs(): { tone: Record<SenderTone, [Tint, Tint][]>; dot: Record<SenderTone, [Tint, Tint][]> } {
  const out = { tone: { light: [], deep: [] }, dot: { light: [], deep: [] } } as ReturnType<typeof vividSenderPairs>;
  for (const page of TINTS) for (const sender of TINTS) {
    const r = vividSenderName(page, sender);
    (r.kind === "tone" ? out.tone[r.tone] : out.dot[r.dot]).push([page, sender]);
  }
  return out;
}
