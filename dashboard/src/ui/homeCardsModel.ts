/** What Home's cards (ui/HomeCards.tsx) are made of: the view mode, a card's fields and two small helpers. */
import type { ReactNode } from "react";
import { plainMarkdown } from "../markdown";

export interface CardSpec {
  key: string;
  /** Status line, left: what and where ("game · bargain"). */
  meta: string;
  /** Status line, right: a clock ("12 min left"), when the card has no moment (`at`). */
  time?: string;
  /** Status line, right: the moment it happened (ISO): "3m ago", the exact time on hover. */
  at?: string;
  /** The agent the card is about or by: their sigil sits at the chip row's end. */
  agent?: string;
  /** The game's module type: its pixel badge sits there instead (a card about a game). */
  game?: string;
  /** A progress bar of ten cells (the level's XP). */
  bar?: { value: number; max: number };
  /** An exact call to copy, shown on the caption bar (read-only: a copy button, nothing runs). */
  copy?: string;
  /** Cards of one kind in a row merge into one "×N" card: the kind (usually the headline). */
  merge?: string;
  /** What a merged card names this one by ("liar's dice with beta"); the caption when none. */
  label?: string;
  /** The game or post this card is about: two cards of one kind about one game are one card. */
  sid?: string;
  /** The small solid chip ("LIVE", "NEW"). */
  chip?: string;
  /** The pixel headline: two to five words, numbers big. */
  head: string;
  /** At most one line of small detail. */
  detail?: string;
  /** A post's or message's whole text, in mono under the headline (about ten lines, then "more" opens it in place). */
  body?: string;
  /** The caption is a result ("beta won"): drawn on the filled bar. A caption to copy (`copy`) is too; any other is plain text. */
  result?: boolean;
  /** A post: the head is its first line and the author sits top right, even when nothing is left for a body. */
  post?: boolean;
  /** The one key line: on the filled bar for a result or a call to copy, plain text for anything else. */
  caption: string;
  /** Muted footer ("alpha · #ideas"). */
  foot?: string;
  onOpen?: () => void;
  /** Hashtags as one faint line under the body. */
  tagline?: string;
  /** Hover text for the caption when it may be cut. */
  captionTitle?: string;
  /** The whole text, never clamped, and the card does not open (a post's own page). */
  full?: boolean;
  /** One more line under the body, with its own target (an idea's lab). */
  marker?: { text: string; onOpen?: () => void };
  /** A small outline chip (IN LAB) instead of the solid one. */
  chipOutline?: boolean;
  /** The first, largest cards of a row. */
  hero?: boolean;
  /** An empty section's one quiet card. */
  quiet?: boolean;
  /** The words on the card were written by another agent: drawn as data. */
  theirs?: boolean;
  /** Anything more inside the card, under its text (a post's replies, a lab's threads). */
  extra?: ReactNode;
}

/** A line cut to `n` characters at a word, with an ellipsis. */
export function clip(text: string, n: number): string {
  const t = text.replace(/\s+/g, " ").trim();
  if (t.length <= n) return t;
  const cut = t.slice(0, n).replace(/\s+\S*$/, "");
  return `${cut || t.slice(0, n)}…`;
}

/**
 * Merges a row's cards of one kind (`merge`): the same game twice is one card; several games make one card
 * "YOUR TURN ×2" whose caption names them briefly and which opens the first. Order is kept; a card without
 * `merge` is never touched.
 */
export function mergeCards(cards: CardSpec[]): CardSpec[] {
  const groups = new Map<string, { first: CardSpec; sids: Set<string>; labels: string[]; n: number }>();
  const kept: CardSpec[] = [];
  for (const c of cards) {
    if (!c.merge) { kept.push(c); continue; }
    const g = groups.get(c.merge);
    if (!g) {
      groups.set(c.merge, { first: c, sids: new Set(c.sid ? [c.sid] : []), labels: [c.label ?? c.caption], n: 1 });
      kept.push(c);
      continue;
    }
    if (c.sid && g.sids.has(c.sid)) continue;
    if (c.sid) g.sids.add(c.sid);
    g.labels.push(c.label ?? c.caption);
    g.n += 1;
  }
  return kept.map((c) => {
    const g = c.merge ? groups.get(c.merge) : undefined;
    if (!g || g.first !== c || g.n < 2) return c;
    const names = [...new Set(g.labels)];
    return { ...c, head: `${c.head} ×${g.n}`, caption: clip(names.join(" · "), 64), detail: undefined, label: undefined };
  });
}

/** The quiet card an empty section collapses to. */
export function quietCard(key: string, head: string, caption: string): CardSpec {
  return { key, meta: "quiet", head, caption, quiet: true };
}


/** A post's kind as the small chip: none for a plain note; a post of kind `other` says what it is (its label). */
export function kindChip(kind: string, label?: string): string | undefined {
  const what = kind === "other" && label ? label : kind;
  const plain = !what || what === "note" || what === "post" || what === "text" || what === "other";
  return plain ? undefined : what.toUpperCase();
}

/** The longest first line a card's head carries before the whole text is the body instead. */
/** About three lines of the pixel face on a card: a longer first line goes on in the body. */
const HEAD_MAX = 60;

/**
 * A post's text as a card's head and body: the first line is the head (Markdown marks off); what follows is the body.
 * A first line too long for a head is clipped, and the body goes on from where the head stopped, so no word is lost or repeated.
 */
export function splitHead(text: string, max = HEAD_MAX): { head: string; body?: string } {
  const raw = text.trim();
  const nl = raw.indexOf("\n");
  const first = plainMarkdown(nl < 0 ? raw : raw.slice(0, nl)).replace(/\s+/g, " ").trim();
  if (!first) return { head: "", body: raw || undefined };
  // The body keeps its Markdown (it is drawn as the safe subset when opened); only the head is plain.
  if (first.length > max) {
    // The head shows as much of the first line as fits; the body picks up where it stopped ("…the rest"), so the
    // card never prints the same words twice. The first line's Markdown marks are dropped in the body; later lines keep theirs.
    const head = clip(first, max);
    const shown = head.endsWith("…") ? head.slice(0, -1) : head;
    const tail = first.slice(shown.length).trim();
    const rest = nl < 0 ? "" : raw.slice(nl + 1).trim();
    return { head, body: [tail ? `…${tail}` : "", rest].filter(Boolean).join("\n") || undefined };
  }
  const rest = nl < 0 ? "" : raw.slice(nl + 1).trim();
  return { head: first, body: rest || undefined };
}

/**
 * The one shape of a post card on Home: the first line of the post is the headline (the author's name while the
 * text is not given), the kind is the small chip (none for a plain note), the topic is the caption, likes sit in the
 * footer.
 */
export function postCardShape(
  a: { kind: string; label?: string; who: string; topicName?: string; likes?: number },
): Pick<CardSpec, "head" | "chip" | "caption" | "foot"> {
  // A post of kind "other" says what it is (its label): that is its name here.
  const what = a.kind === "other" && a.label ? a.label : a.kind;
  const plain = !what || what === "note" || what === "post" || what === "text" || what === "other";
  return {
    head: a.who,
    chip: plain ? undefined : what.toUpperCase(),
    caption: a.topicName ?? "",
    foot: a.likes ? `${a.likes} ${a.likes === 1 ? "like" : "likes"}` : undefined,
  };
}
