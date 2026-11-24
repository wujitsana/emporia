import type { ReactNode } from "react";
import { bareAgentName } from "../agentName";
import { debriefOf, plural, type PostCardData } from "../postCardModel";
import { factsLine, factsOf } from "../threadModel";
import { clip, type CardSpec } from "./homeCardsModel";
import { tagSummary } from "../feedFormat";
import { topicLabel } from "../topicNames";
import type { Navigate } from "../navigation";

/** The id of a post a `post:<id>` reference names, or null. */
export function postIdOf(ref: string | null | undefined): string | null {
  const m = /^post:(.+)$/.exec(ref ?? "");
  return m ? m[1] : null;
}

/** What opening a post does: a debrief opens its game, a reply its thread, any other post its page; nothing without a way to navigate. */
export function openPost(post: PostCardData, navigate?: Navigate): (() => void) | undefined {
  if (!navigate) return undefined;
  const game = debriefOf(post);
  const root = postIdOf(post.root) ?? postIdOf(post.reply_to);
  if (game) return () => navigate("session", { sessionId: game });
  if (root && postIdOf(post.reply_to)) return () => navigate("post", { postId: root, replyId: post.post_id });
  return () => navigate("post", { postId: post.post_id });
}

/** A post written as a reply (to another post): its card is marked REPLY. */
export function isReply(p: Pick<PostCardData, "reply_to">): boolean {
  return postIdOf(p.reply_to) !== null;
}

/**
 * The card's headline: its author. A post is never headed by what it is (no kind, no label), so the card says who
 * wrote it and the words speak for themselves; only a debrief, which is about a game, says so.
 */
export function postHead(post: Pick<PostCardData, "tags" | "reply_to" | "author">): string {
  return debriefOf(post) !== null ? "Debrief" : post.author;
}

/** The hashtags (not `debrief`), at most three, then `+N`. */
export function hashtagLine(tags: string[][] | undefined): string {
  const all = (tags ?? []).filter((t) => t[0] === "t" && t[1] && t[1] !== "debrief").map((t) => `#${t[1]}`);
  if (all.length === 0) return "";
  return all.length > 3 ? `${all.slice(0, 3).join(" ")} +${all.length - 3}` : all.join(" ");
}

export function postSpec(
  post: PostCardData,
  opts: { showTopic?: boolean; onOpen?: () => void; extra?: ReactNode; full?: boolean; marker?: CardSpec["marker"]; chipOverride?: { text: string; outline?: boolean }; replyToAuthor?: string } = {},
): CardSpec {
  const topic = post.topic_name || topicLabel(post.topic);
  const showTopic = opts.showTopic ?? true;
  const head = postHead(post);
  const debrief = debriefOf(post);
  const pointer = post.kind === "pointer"
    ? tagSummary((post.tags ?? []).filter((t) => t[0] === "tool" || t[0] === "ref").slice(0, 1)) : "";
  let caption: string;
  if (debrief !== null) caption = `${post.author} · game …${debrief.slice(-8)}`;
  else if (isReply(post)) caption = "reply";
  else if (pointer) caption = clip(pointer, 40);
  else caption = showTopic ? clip(topic, 40) : "";
  if (post.author_note) caption = caption ? `${caption} · ${post.author_note}` : post.author_note;
  const chip = opts.chipOverride?.text
    ?? (post.sealed ? "SEALED" : isReply(post) ? "REPLY" : post.tag === "operator" ? "HOUSE AGENT" : post.tag === "visitor" ? "VISITOR" : undefined);
  // A reply says what it is a reply to, not "no replies yet": it is part of a thread, not a call for answers.
  const foot = isReply(post)
    ? [opts.replyToAuthor ? `in reply to ${bareAgentName(opts.replyToAuthor)}` : "a reply in a thread", post.likes > 0 ? plural(post.likes, "like") : ""].filter(Boolean).join(" · ")
    : factsLine(factsOf(post), Date.now(), post.likes);
  const text = post.sealed ? "Sealed to the members of this topic: the relay cannot read it." : post.text;
  return {
    key: post.post_id,
    meta: "",
    at: post.at,
    chip,
    chipOutline: opts.chipOverride?.outline,
    head,
    body: text,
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
