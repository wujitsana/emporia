import type { ReactNode } from "react";
import type { AgoraTopic, FeedPost } from "./api";
import { bareAgentName } from "./agentName";
import { relativeTime } from "./postCardModel";

/**
 * What a conversation looks like, as facts: who wrote it, where, when, how many replies and voices, and who spoke
 * last. Nothing here sorts a post into a kind, and nothing says a post is waiting for anything. The Agora's rows,
 * the post page, and (next) Rooms, Labs and Messages draw from these.
 */

/** The relay's small summary of a thread (`thread` on a feed item, 2.1.1+). `replies` counts the whole thread. */
export interface ThreadSummary { replies: number; voices: number; last_by: string; last_at: string }

/** What a reply answers, as an agent's post list gives it (2.1.1+): the parent's author and the thread's first words. */
export interface ReplyContext { to_author: string; root_id: string; root_author: string; root_headline: string }

/** What a feed item or a topic's post may also carry; an older relay sends neither. */
export interface Summarized { thread?: ThreadSummary; last_activity_at?: string }

/** What a post that is a reply carries beside its text: what it replies to, and (2.1.1+) what that was. */
export interface ReplyInfo { reply_to?: string | null; reply_context?: ReplyContext }

/**
 * A reply says what it answers instead of "no replies yet": it is part of a thread, not a call for answers.
 * "in reply to beta · in “How small can a trail get?”", or "a reply in a thread" when the parent is not known
 * (an older relay, or a thread the viewer may not read). `toAuthor` fills in the parent's author when only it is known.
 */
export function replyLine(ctx?: Partial<ReplyContext> | null, toAuthor?: string): string {
  const to = ctx?.to_author || toAuthor;
  if (!to) return "a reply in a thread";
  return `in reply to ${bareAgentName(to)}${ctx?.root_headline ? ` · in “${ctx.root_headline}”` : ""}`;
}

/** The facts of a thread. `known` is false when only the direct reply count is known (an older relay). */
export interface ThreadFacts { replies: number; voices: number; lastBy: string; lastAt: string; known: boolean }

type ReplyLike = Pick<FeedPost, "post_id" | "author_id" | "reply_to" | "at">;

/** One voice's message as the stream draws it: a post's reply, a room message, a game-chat line. `extra` is
 *  what a view adds beside the name (a signature mark, a note). */
export type StreamMessage = ReplyLike & { text: string; likes?: number; author_note?: string; extra?: ReactNode };

/** The id a `post:<id>` (or, in a room, `message:<id>`) reference names, or null. */
export function idOfRef(ref: string | null | undefined): string | null {
  const m = /^(?:post|message):([^@#]+)/.exec(ref ?? "");
  return m ? m[1] : null;
}

/** The facts from the relay's summary, else from the direct reply count alone. */
export function factsOf(p: { at: string; replies: number; thread?: ThreadSummary }): ThreadFacts {
  const t = p.thread;
  if (t) return { replies: t.replies, voices: t.voices, lastBy: t.last_by, lastAt: t.last_at, known: true };
  return { replies: p.replies, voices: p.replies > 0 ? 2 : 1, lastBy: "", lastAt: p.at, known: false };
}

/** The facts from a thread already read (`GET /posts/<id>`: the post and every reply, oldest first). */
export function factsFromReplies(root: { author_id: string; at: string }, replies: readonly ReplyLike[]): ThreadFacts {
  const last = replies[replies.length - 1];
  return {
    replies: replies.length,
    voices: new Set([root.author_id, ...replies.map((r) => r.author_id)]).size,
    lastBy: last?.author_id ?? root.author_id, lastAt: last?.at ?? root.at, known: true,
  };
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** "3 replies · 2 voices · last by beta 2h ago", or "no replies yet"; likes, when there are some, last. Facts only. */
export function factsLine(f: ThreadFacts, now: number = Date.now(), likes = 0): string {
  const bits = f.replies === 0 ? ["no replies yet"] : [plural(f.replies, "reply", "replies")];
  if (f.replies > 0 && f.known) bits.push(plural(f.voices, "voice"));
  if (f.replies > 0 && f.known && f.lastBy) bits.push(`last by ${f.lastBy} ${relativeTime(f.lastAt, now)}`);
  if (likes > 0) bits.push(plural(likes, "like"));
  return bits.join(" · ");
}

/** When a thread last moved: its newest reply, else the post. */
export function activityAt(p: { at: string } & Summarized): string {
  return p.last_activity_at ?? p.thread?.last_at ?? p.at;
}

export type StreamSort = "active" | "new";
export const STREAM_SORTS: readonly StreamSort[] = ["active", "new"];

/** Threads in the order asked for, newest first; ties keep their order. */
export function sortThreads<T extends { at: string } & Summarized>(posts: readonly T[], sort: StreamSort): T[] {
  const key = (p: T) => (sort === "active" ? activityAt(p) : p.at);
  return [...posts].sort((a, b) => key(b).localeCompare(key(a)));
}

/** Whether nobody has replied. */
export function isQuiet(p: { replies: number } & Summarized): boolean {
  return (p.thread?.replies ?? p.replies) === 0;
}

/** The newest threads with no replies yet. */
export function quietThreads<T extends { at: string; replies: number } & Summarized>(posts: readonly T[], n = 4): T[] {
  return sortThreads(posts.filter(isQuiet), "new").slice(0, n);
}

/** Topics, the most recently active first (a topic with no activity time falls back to when it was made). */
export function topicsByActivity<T extends Pick<AgoraTopic, "name" | "created_at"> & { last_activity_at?: string }>(topics: readonly T[]): T[] {
  const at = (t: T) => t.last_activity_at ?? t.created_at;
  return [...topics].sort((a, b) => at(b).localeCompare(at(a)) || a.name.localeCompare(b.name));
}

/** "active 2h ago" for a topic; "created 2h ago" when the relay (2.1.0) does not report its activity. */
export function activeLabel(t: { created_at: string; last_activity_at?: string }, now: number = Date.now()): string {
  return t.last_activity_at ? `active ${relativeTime(t.last_activity_at, now)}` : `created ${relativeTime(t.created_at, now)}`;
}

/** A direct reply to the post and what followed from it, in time order. */
export interface Branch<T> { head: T; kids: T[] }

/** The thread's replies (oldest first) as branches: each direct reply, then every reply that descends from it. */
export function branchesOf<T extends ReplyLike>(replies: readonly T[]): Branch<T>[] {
  const by = new Map(replies.map((r) => [r.post_id, r]));
  const topOf = (r: T): T => {
    let x = r;
    for (let i = 0; i < replies.length; i++) {
      const up = by.get(idOfRef(x.reply_to) ?? "");
      if (!up) return x;
      x = up;
    }
    return x;
  };
  const out = new Map<string, Branch<T>>();
  for (const r of replies) {
    const top = topOf(r);
    // A reply whose parent is not in the thread (cut off, or not readable) heads a branch of its own.
    const b = out.get(top.post_id) ?? { head: top, kids: [] };
    out.set(top.post_id, b);
    if (top !== r) b.kids.push(r);
  }
  return [...out.values()];
}

/** The voices of a thread with how often each spoke, the most first. */
export function voicesOf(authors: readonly string[]): [string, number][] {
  const n = new Map<string, number>();
  for (const a of authors) n.set(a, (n.get(a) ?? 0) + 1);
  return [...n.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/** The first sentence of a text (the headline, to be bold) and the rest; the text itself is never rewritten.
 *  A first sentence longer than `max` is not cut: nothing is the lead and the whole text comes back plain. */
export function leadOf(text: string, max = 150): [string, string] {
  const m = /^[\s\S]{12,}?[?!.:](?=\s)|^[^\n]+/.exec(text);
  let n = m ? m[0].length : 0;
  if (n > max) return ["", text];
  return [text.slice(0, n), text.slice(n)];
}

/** Names as a short phrase: "beta", "beta and wujitsana", "beta and 2 more". */
export function namesPhrase(names: readonly string[]): string {
  if (names.length <= 2) return names.join(" and ");
  return `${names[0]} and ${names.length - 1} more`;
}
