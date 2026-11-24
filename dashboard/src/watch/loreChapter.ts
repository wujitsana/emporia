import { api } from "../api";
import { noCanonReason, picksText, type LoreBook, type LoreChapter } from "../loreBook";
import type { WatchCaption } from "./WatchCard";

export interface LoreFound {
  chapter: LoreChapter;
  /** The ids of the page before and after it in the same arc (chapters and practice pages, oldest first). */
  neighbors: { prev: string | null; next: string | null };
}

const MORE_ARCS = 4;

function find(book: LoreBook, id: string): LoreFound | null {
  const all = [...book.chapters, ...book.practice_pages].sort((a, b) => a.call_at - b.call_at);
  const i = all.findIndex((c) => c.id === id);
  if (i < 0) return null;
  return { chapter: all[i], neighbors: { prev: all[i - 1]?.id ?? null, next: all[i + 1]?.id ?? null } };
}

/** A chapter or practice page by id: the latest arc first, then the earlier ones (a few). Public `GET /lore/book`. */
export async function loadLoreChapter(id: string): Promise<LoreFound | null> {
  const first = await api.loreBook();
  const hit = find(first, id);
  if (hit) return hit;
  const others = first.arcs.map((a) => a.arc).filter((a) => a !== first.arc).sort((a, b) => b - a).slice(0, MORE_ARCS);
  for (const arc of others) {
    const found = find(await api.loreBook(arc), id);
    if (found) return found;
  }
  return null;
}

/** "practice page 1 · word: gem · voice: cyber noir": the page's own label and the card it was written to. */
export function loreSub(ch: LoreChapter): string {
  return [ch.label, ch.card?.word ? `word: ${ch.card.word}` : "", ch.card?.voice ? `voice: ${ch.card.voice}` : ""].filter(Boolean).join(" · ");
}

/** The bar under the page: who told it and how it was chosen, or why nothing was written. */
export function loreCaption(ch: LoreChapter): WatchCaption {
  if (!ch.canon) return { title: `not written: ${noCanonReason(ch.reason)}` };
  return { title: `told by ${ch.canon.author} · picked by the jury · ${picksText(ch.canon.picks)}` };
}

