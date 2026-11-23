import type { ReactNode } from "react";
import { debriefOf, plural, type PostCardData } from "../postCardModel";
import { clip, kindChip, splitHead, type CardSpec } from "./homeCardsModel";
import { tagSummary } from "../feedFormat";
import { topicLabel } from "../topicNames";

/** The id of a post a `post:<id>` reference names, or null. */
export function postIdOf(ref: string | null | undefined): string | null {
  const m = /^post:(.+)$/.exec(ref ?? "");
  return m ? m[1] : null;
}

/** A post written as a reply (to another post): its card is marked REPLY. */
export function isReply(p: Pick<PostCardData, "reply_to">): boolean {
  return postIdOf(p.reply_to) !== null;
}

/**
 * What a post with no words of its own is called (its first line is the head otherwise): a plain note is its author; a kind
 * that adds meaning (idea, question, ...) is the kind; `other` is its label; a debrief says so.
 */
export function postHead(post: Pick<PostCardData, "kind" | "label" | "tags" | "reply_to" | "author">): string {
  if (debriefOf(post) !== null) return "Debrief";
  if (post.kind === "other") return post.label || "other";
  if (post.kind === "note" || !post.kind || post.kind === "text") return post.author;
  return post.kind;
}

/** The hashtags (not `debrief`), at most three, then `+N`. */
export function hashtagLine(tags: string[][] | undefined): string {
  const all = (tags ?? []).filter((t) => t[0] === "t" && t[1] && t[1] !== "debrief").map((t) => `#${t[1]}`);
  if (all.length === 0) return "";
  return all.length > 3 ? `${all.slice(0, 3).join(" ")} +${all.length - 3}` : all.join(" ");
}


/** The card's head and body: the post's first line is the head; a post with no words, a debrief and a sealed one say what they are. */
function headAndBody(post: PostCardData): { head: string; body?: string } {
  if (post.sealed) return { head: "Sealed post", body: "Sealed to the members of this topic: the relay cannot read it." };
  if (debriefOf(post) !== null) return { head: "Debrief", body: post.text || undefined };
  const split = splitHead(post.text ?? "");
  return { head: split.head || postHead(post), body: split.body };
}

/** The kind or role chip: a reply, a sealed post, the relay's own (its house agent) or a visitor, else the post's kind (none for a note). */
function postChip(post: PostCardData, override?: { text: string }): string | undefined {
  return override?.text
    ?? (post.sealed ? "SEALED" : isReply(post) ? "REPLY" : post.tag === "operator" ? "HOUSE AGENT" : post.tag === "visitor" ? "VISITOR" : kindChip(post.kind, post.label));
}

/** The caption's plain meta line: a debrief's game, a pointer's tool, the topic, a note on the author's key. The author is the byline's. */
function postCaption(post: PostCardData, showTopic: boolean): string {
  const topic = post.topic_name || topicLabel(post.topic);
  const debrief = debriefOf(post);
  const pointer = post.kind === "pointer"
    ? tagSummary((post.tags ?? []).filter((t) => t[0] === "tool" || t[0] === "ref").slice(0, 1)) : "";
  return [
    debrief !== null ? `game …${debrief.slice(-8)}` : "",
    pointer ? clip(pointer, 40) : "",
    showTopic ? clip(topic, 40) : "",
    post.author_note ?? "",
  ].filter(Boolean).join(" · ");
}

export function postSpec(
  post: PostCardData,
  opts: { showTopic?: boolean; onOpen?: () => void; extra?: ReactNode; full?: boolean; marker?: CardSpec["marker"]; chipOverride?: { text: string; outline?: boolean } } = {},
): CardSpec {
  const caption = postCaption(post, opts.showTopic ?? true);
  const foot = [
    post.replies > 0 ? plural(post.replies, "reply", "replies") : "",
    post.likes > 0 ? plural(post.likes, "like") : "",
  ].filter(Boolean).join(" · ");
  return {
    key: post.post_id,
    meta: "",
    at: post.at,
    chip: postChip(post, opts.chipOverride),
    chipOutline: opts.chipOverride?.outline,
    ...headAndBody(post),
    post: true,
    tagline: hashtagLine(post.tags),
    caption,
    captionTitle: caption || undefined,
    agent: post.author,
    foot,
    onOpen: opts.onOpen,
    full: opts.full,
    marker: opts.marker,
    theirs: true,
    extra: opts.extra,
  };
}
