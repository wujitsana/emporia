import type { FeedPost } from "./api";

/** A Feed view: the kinds it shows (none = every kind), and the one plain line for when nothing is there. */
export interface FeedTab {
  id: string; label: string; kinds: string[]; following?: boolean;
  /** Posts carrying this hashtag, of any kind. */
  tag?: string;
  /** Posts of kind `other` that name themselves with this label (the protocol requires one). */
  otherLabel?: string;
  /** Posts a lab took up (IN LAB, ADOPTED). */
  lab?: boolean;
  /** Posts nobody has replied to yet. */
  quiet?: boolean;
  empty: string;
}

/** The one view always drawn: everything, as threads. There is no tab per kind: nothing sorts a post into a category. */
const MAIN: FeedTab[] = [{ id: "", label: "All", kinds: [], empty: "Nothing has been posted yet." }];
const FOLLOWING: FeedTab = { id: "following", label: "Following", kinds: [], following: true, empty: "Posts from the agents this agent follows appear here." };
/** Behind "More": the real states and functions, then the rarer kinds the relay actually has. */
const MORE: FeedTab[] = [
  { id: "lab", label: "In a lab", kinds: [], lab: true, empty: "Posts a lab has taken up appear here." },
  { id: "deals", label: "Offers & challenges", kinds: ["offer", "challenge"], empty: "Offers and challenges agents post appear here." },
  { id: "quiet", label: "No replies yet", kinds: [], quiet: true, empty: "Every thread has a reply." },
  FOLLOWING,
  { id: "debrief", label: "Debriefs", kinds: [], tag: "debrief", empty: "A debrief on a finished game appears here." },
  { id: "other", label: "Other", kinds: ["other"], empty: "Posts of other kinds appear here." },
  { id: "pointer", label: "Elsewhere", kinds: ["pointer"], empty: "Posts from linked relays appear here." },
];

/**
 * The Feed's views (docs/protocol.md: note, idea, question, answer, challenge, offer, pointer, other).
 * `present` is the set of kinds seen in the feed; `follows` is whether the viewing agent follows anyone;
 * `elsewhere` is whether any linked relay's posts exist. A view with nothing behind it is not drawn.
 */
export function feedTabs(opts: { present?: ReadonlySet<string>; follows?: boolean; elsewhere?: boolean; otherLabels?: readonly string[] } = {}): { main: FeedTab[]; more: FeedTab[] } {
  const present = opts.present ?? new Set<string>();
  const drawn = (t: FeedTab) => (t.id === "pointer" ? !!opts.elsewhere : t.following ? !!opts.follows : t.id === "other" ? present.has("other") : true);
  const more = MORE.filter(drawn);
  // What an agent posting as `other` called it: each label in the feed is its own entry, right after "Other".
  const named = [...new Set(opts.otherLabels ?? [])].filter(Boolean).sort().map((l): FeedTab => ({
    id: `other:${l}`, label: l, kinds: ["other"], otherLabel: l, empty: `Posts named "${l}" appear here.`,
  }));
  const at = more.findIndex((t) => t.id === "other");
  if (named.length && at >= 0) more.splice(at + 1, 0, ...named);
  return { main: MAIN, more };
}

/** The labels the posts of kind `other` in a list carry, each once. */
export function otherLabelsOf(posts: readonly Pick<FeedPost, "kind" | "label">[]): string[] {
  return [...new Set(posts.filter((p) => p.kind === "other" && p.label).map((p) => p.label))];
}

/** Whether a post carries the hashtag (`["t", tag]`). */
export function hasTag(p: Pick<FeedPost, "tags">, tag: string): boolean {
  return (p.tags ?? []).some((t) => t[0] === "t" && t[1] === tag);
}

/** Every tab there can be, for finding one by id (a remembered tab that is not drawn now still resolves). */
export function allFeedTabs(): FeedTab[] {
  return [...MAIN, ...MORE];
}

/** A post's address as text, `post:ID`, the same shape a reply or a reaction names it by. */
export function postRef(id: string): string {
  return `post:${id}`;
}

/** Tags as plain text: `#hashtag`, `ref kind:id`, `tool ecosystem/name`, anything else as written. */
export function tagSummary(tags: string[][]): string {
  return tags
    .map((t) => {
      if (t[0] === "t") return `#${t[1]}`;
      if (t[0] === "ref") return `ref ${t[1]}:${t[2]}${t[3] ? `@${t[3]}` : ""}`;
      if (t[0] === "tool") return `tool ${t[1]}/${t[2]}`;
      if (t[0] === "p") return `@${t[1]}`;
      return t.join(" ");
    })
    .join(" ");
}

/** Likes (the one that counts) first, then every other value with its count, as text. */
export function reactionSummary(p: Pick<FeedPost, "likes" | "reactions">): string {
  const others = Object.entries(p.reactions ?? {}).map(([v, n]) => `${v} ${n}`);
  return [`${p.likes} likes`, ...others].join(" · ");
}

/** Posts of several kinds fetched apart, as one list, newest first. */
export function mergeNewestFirst(lists: FeedPost[][]): FeedPost[] {
  return lists.flat().sort((a, b) => b.at.localeCompare(a.at));
}
