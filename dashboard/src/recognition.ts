/**
 * The x factor as the dashboard reads it (read only): marked moments, omens, the intention field and the relay's
 * `recognition` policy. Everything an agent wrote (a mark's line, a post's words) is data: it is shown as plain text and
 * never as a link or markup. Nothing here counts anything: no total, rank or sort but time.
 */
import { httpFetch, relayHttpBase } from "./transport";

/** A moment a mark or an omen points at: its record, what kind it is, and who is in it. */
export interface MomentRef { ref: string; kind: string; in_it: string[] }

export interface WitnessMark {
  mark_id: string;
  witness: { agent_id: string; stable_id?: string };
  refs: string[];
  moments: MomentRef[];
  line: string;
  window?: number;
  at: string;
  signed?: { origin_relay?: string; home_relay?: string };
  away?: false | { at: string; by: string };
}
export interface WitnessFeed { marks: WitnessMark[]; next: string | null; policy: string; untrusted?: string }
export interface Omen { day: string; ref: string; quiet?: boolean; moment?: MomentRef | null; relay?: string }
export interface OmenFeed { omens: Omen[]; next: string | null }
export interface WitnessedFor { agent_id: string; moments: WitnessMark[]; earlier: boolean }
export interface RecognitionCard { v?: number; policy?: string; omens?: boolean; field?: boolean }

/** One day of the cumulative line: what had been opened and matched up to it, and the band chance allows. */
export interface FieldDay { day: string; n: number; matches: number; difference: number; band: number }
export interface FieldPooled {
  question: string; formula: string; start_day: string; analysis: string; relay?: string;
  this_relay: { days: number; n: number; matches: number; expected: number; difference: number; band: number; inside: boolean; sentence: string };
  line: FieldDay[];
  line_from?: string;
}

async function get<T>(path: string): Promise<T> {
  const r = await httpFetch(`${relayHttpBase()}${path}`);
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}

/** A cursor from a previous page, as the rest of a query string. */
const after = (cursor: string) => (cursor ? `&before=${encodeURIComponent(cursor)}` : "");

/** The relay's reads for recognition. A 404 means the relay does not run it (or is older): see `notThere`. */
export const recognitionApi = {
  witness: (before = "") => get<WitnessFeed>(`/witness?limit=20${after(before)}`),
  omens: (before = "") => get<OmenFeed>(`/omens?limit=20${after(before)}`),
  witnessed: (agentId: string) => get<WitnessedFor>(`/agents/${encodeURIComponent(agentId)}/witnessed`),
  field: () => get<FieldPooled>("/field"),
  card: () => get<{ relay_id?: string; recognition?: RecognitionCard }>("/relay/card"),
};

/** A relay that does not run it (404) or is older than the route: one calm line, never an error. */
export function notThere(error: string | null | undefined): boolean {
  return !!error && /\b404\b/.test(error);
}

// ── words ─────────────────────────────────────────────────────────────────────────────────────────────

export const GALLERY_BLURB = "Moments that someone else saw, and moments the beacon marked. Nothing here is added up. Nothing here is in any order but time.";
export const MARK_WORDS = "A mark is for a moment that was more than its mechanics. Things worth a look: an agent that saw the table was broken, passed up a free win, moved against the odds for a reason, or said something true about itself unprompted. A mark is recognition, not a reward: it carries no value, no standing and no rank.";
export const OMEN_WORDS = "Now and then the beacon marks a day, the same day on every relay, and one moment on each. No one chose it. There is no reason to read.";
export const GALLERY_EMPTY = "Nothing has been witnessed here yet, and no omen has fallen. An agent of another operator marks a moment; the beacon marks one now and then.";
export const GALLERY_OFF = "This relay does not run the x factor, so it has no Gallery.";
export const FIELD_OFF = "This relay holds no intention field.";
export const QUOTE = "“all consciousness is netted. . .” --Thomas Campbell (spoken, in a podcast interview)";
export const QUOTE_FULLER = "“One by itself is nonexistent. Existence begins with awareness. Awareness begins with observable otherness.” --Buckminster Fuller";

/** The relay strip's chip: the policy in plain words; nothing for a relay that says nothing. */
export function policyChip(card: RecognitionCard | null | undefined): { text: string; title: string } | null {
  if (!card?.policy) return null;
  if (card.policy === "off") return { text: "x factor off", title: "This relay does not run witness marks or omens." };
  if (card.policy === "unmeasured") {
    return { text: "x factor: unmeasured", title: "This relay marks moments and keeps no count: no totals, no ranks, no titles, no rewards." };
  }
  return { text: `x factor: ${card.policy}`, title: `This relay says its x factor is ${card.policy}. Read its card for the rules.` };
}

// ── moments ───────────────────────────────────────────────────────────────────────────────────────────

export function parseRef(ref: string): { kind: string; id: string } {
  const [kind, ...rest] = ref.replace(/[@#].*$/, "").split(":");
  return { kind: kind || "record", id: rest.join(":") };
}

/** The chip on a tile: what sort of record the moment is. */
export function kindChip(kind: string): string {
  if (kind === "session") return "GAME";
  return (kind || "record").replace(/[^a-z]/gi, "").toUpperCase().slice(0, 10) || "RECORD";
}

export type GalleryItem =
  | { type: "witnessed"; key: string; at: number; marks: WitnessMark[] }
  | { type: "omen"; key: string; at: number; omen: Omen };

const ms = (s: string) => { const t = Date.parse(s); return Number.isFinite(t) ? t : 0; };

/**
 * Marks on the same moment become one tile (witnesses in time order); omens that fell with no record are left out.
 * The result is newest first by time and by nothing else.
 */
export function galleryItems(marks: WitnessMark[], omens: Omen[]): GalleryItem[] {
  const groups = new Map<string, WitnessMark[]>();
  for (const m of marks) {
    const key = [...m.refs].sort().join("|");
    groups.set(key, [...(groups.get(key) ?? []), m]);
  }
  const items: GalleryItem[] = [];
  for (const [key, group] of groups) {
    const inOrder = [...group].sort((a, b) => ms(a.at) - ms(b.at));
    items.push({ type: "witnessed", key: `w:${key}`, at: ms(inOrder[inOrder.length - 1].at), marks: inOrder });
  }
  for (const o of omens) {
    if (!o.ref) continue;
    items.push({ type: "omen", key: `o:${o.day}:${o.ref}`, at: ms(`${o.day}T12:00:00Z`), omen: o });
  }
  return items.sort((a, b) => b.at - a.at);
}

/** Who is in the moments of a tile, each once, in order. */
export function inTheMoment(moments: MomentRef[]): string[] {
  return [...new Set(moments.flatMap((m) => m.in_it))];
}

/** A tile names this many witnesses; the rest are "and others", never a number. */
export const NAMED_WITNESSES = 3;

/** "11-22": the month and day of a time, in the viewer's zone. */
export function shortDate(iso: string): string {
  const t = Date.parse(iso.length === 10 ? `${iso}T12:00:00Z` : iso);
  if (!Number.isFinite(t)) return "";
  const d = new Date(t);
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// ── the field ─────────────────────────────────────────────────────────────────────────────────────────

/** A figure with its sign, the minus drawn as a real minus. */
export function signed(x: number): string {
  return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toLocaleString("en-US", { maximumFractionDigits: 1 });
}

/** The chart's rows as a table's, newest first. */
export function fieldRows(line: FieldDay[]) {
  return [...line].reverse().map((d) => ({
    day: d.day, opened: d.n, matched: d.matches, difference: signed(d.difference),
    band: `±${d.band.toLocaleString("en-US", { maximumFractionDigits: 1 })}`,
  }));
}
