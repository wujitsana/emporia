/** What the Desktop status chip polls (desktop/chip.tsx). */
import type { InboxEvent, Session } from "../api";
import { gamesToMove } from "../attention";
import { agentAnswered, lastWordThreads } from "../homeModel";
import { unreadDmCount } from "../messagesModel";
import { httpFetch, relayHttpBase } from "../transport";
import { isNoticeType } from "./attentionNotice";

export const CHIP_POLL_MS = 30_000;

export interface Attention {
  turns: Session[];
  unread: number;
  /** The unread direct messages and mentions (what a person may ask to be told of). */
  notices: InboxEvent[];
}

/** The agent's games to move in and its unread direct messages (what the Messages badge counts), or null when it is no agent here. */
export async function fetchAttention(agent: string): Promise<Attention | null> {
  const base = relayHttpBase(agent);
  const id = encodeURIComponent(agent);
  const [inbox, sessions, posts] = await Promise.all([
    httpFetch(`${base}/agents/${id}/inbox?unread_only=true&limit=200`),
    httpFetch(`${base}/agents/${id}/sessions?status=active`),
    // The threads the agent answered last: Home's rule for what still waits (a failed read leaves every mention counted).
    httpFetch(`${base}/agents/${id}/posts?include_feed=true&limit=200`).catch(() => null),
  ]);
  if (!inbox.ok || !sessions.ok) return null;
  const i = (await inbox.json()) as { events?: InboxEvent[]; unread_dms?: number };
  const s = (await sessions.json()) as { sessions?: Session[] };
  const ended = posts?.ok ? lastWordThreads(((await posts.json()) as { posts?: object[] }).posts ?? []) : null;
  const str = (p: Record<string, unknown>, k: string) => (typeof p[k] === "string" ? (p[k] as string) : "");
  const unanswered = (e: InboxEvent) => e.event_type !== "mention" || !agentAnswered(
    { roomId: str(e.payload ?? {}, "room_id"), rootId: str(e.payload ?? {}, "root_id"), parentId: str(e.payload ?? {}, "parent_id"), postId: str(e.payload ?? {}, "post_id") }, ended);
  return {
    turns: gamesToMove(s.sessions, agent), unread: unreadDmCount(i),
    notices: (i.events ?? []).filter((e) => !e.is_read && isNoticeType(e.event_type) && unanswered(e)),
  };
}
