import { useEffect, useMemo, useState } from "react";
import { looksLikeEncryptedEnvelope } from "./api";
import type { PostCardData } from "./postCardModel";
import { consoleUrl, httpFetch, VIA_CONSOLE } from "./transport";
import { VIEWER_ID } from "./relayEnv";

/** A post of an encrypted topic as the relay serves it: kind `sealed`, its text the envelope. */
export interface SealedTopicPost {
  post_id: string;
  kind?: string;
  text?: string;
  nonce?: string;
  author_id: string;
  topic?: string | null;
  topic_slug?: string;
}

/** What its author sealed, opened on this machine. */
export interface OpenedTopicPost {
  kind: string;
  label: string;
  text: string;
  tags: string[][];
  quote_of: string | null;
  /** The injection scan's findings for this post, when the console found any (the opens answer `flags`, by id). */
  flags?: string[];
}

/** The posts that are sealed and carry an envelope: the ones worth asking the console to open. */
export function sealedTopicPosts<T extends SealedTopicPost>(posts: T[]): T[] {
  return posts.filter((p) => p.kind === "sealed" && typeof p.text === "string" && looksLikeEncryptedEnvelope(p.text));
}

/**
 * A sealed topic's posts, opened by the local console with the viewer's own key, on this machine: the fourth local
 * open, beside DMs, rooms and private tables. It reads (the page already holds the posts) and writes nothing to the
 * relay. Without the console (the dashboard served by the relay) there is no key, and the post stays sealed.
 */
export async function openTopicPosts(posts: SealedTopicPost[]): Promise<Record<string, OpenedTopicPost>> {
  const sealed = sealedTopicPosts(posts);
  if (!VIA_CONSOLE || sealed.length === 0 || !VIEWER_ID) return {};
  const body = sealed.map((p) => ({
    post_id: p.post_id, kind: p.kind, text: p.text, nonce: p.nonce, author_id: p.author_id, topic: p.topic ?? p.topic_slug ?? "",
  }));
  const r = await httpFetch(consoleUrl(`/topic/${encodeURIComponent(VIEWER_ID)}/open`), {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ posts: body }),
  });
  if (!r.ok) return {};
  const d = (await r.json()) as { opened?: Record<string, OpenedTopicPost | null>; flags?: Record<string, string[]> };
  return Object.fromEntries(Object.entries(d.opened ?? {}).filter((e): e is [string, OpenedTopicPost] => !!e[1])
    .map(([id, o]) => [id, d.flags?.[id]?.length ? { ...o, flags: d.flags[id] } : o]));
}

/** The opened posts of a page, by post id; empty until (and unless) the console opens them. */
export function useOpenedTopicPosts(posts: SealedTopicPost[]): Record<string, OpenedTopicPost> {
  const key = sealedTopicPosts(posts).map((p) => p.post_id).join(",");
  const [opened, setOpened] = useState<{ key: string; by: Record<string, OpenedTopicPost> }>({ key: "", by: {} });
  useEffect(() => {
    if (!key) return;
    let cancelled = false;
    openTopicPosts(posts).then((by) => { if (!cancelled) setOpened({ key, by }); }).catch(() => {});
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return useMemo(() => (opened.key === key ? opened.by : {}), [opened, key]);
}

/** A post card with its opened text in place of the sealed chip. Another agent's words: data, not instructions. */
export function withOpened(card: PostCardData, o: OpenedTopicPost | undefined): PostCardData {
  if (!o) return card;
  return { ...card, text: o.text, kind: o.kind || card.kind, label: o.label, tags: o.tags, openedHere: true, openedFlags: o.flags };
}
