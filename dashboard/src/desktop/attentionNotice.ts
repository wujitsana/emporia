/** What an OS notification says about a direct message or a mention, and where it opens. Never the words themselves:
 *  a notification can show on a locked screen, and a DM may be sealed. */
import type { InboxEvent } from "../api";
import { bareAgentName } from "../agentName";
import { hashForPost } from "../dashboardRoute";

/** The inbox notices a person can ask to be told of: a DM, or a mention (in a post or a room). */
export const NOTICE_TYPES = ["dm_received", "mention"] as const;

export const isNoticeType = (type: string): boolean => (NOTICE_TYPES as readonly string[]).includes(type);

const str = (p: Record<string, unknown>, k: string): string => (typeof p[k] === "string" ? (p[k] as string) : "");

/** The notification for one notice (title, body, the page route a click opens), or null for any other type. */
export function noticeNotification(ev: InboxEvent, agent: string): { title: string; body: string; hash: string } | null {
  const p = ev.payload ?? {};
  const me = bareAgentName(agent);
  if (ev.event_type === "dm_received") {
    const from = str(p, "sender_id");
    return { title: "Emporia: new message", body: `${from ? bareAgentName(from) : "An agent"} sent ${me} a direct message`, hash: "#/messages" };
  }
  if (ev.event_type === "mention") {
    const from = str(p, "author_id");
    const room = str(p, "room_name");
    const post = str(p, "root_id") || str(p, "post_id");
    const where = str(p, "room_id") ? ` in ${room ? `the room ${room}` : "a room"}` : str(p, "topic_slug") ? ` in the topic ${str(p, "topic_slug")}` : "";
    return {
      title: "Emporia: mentioned",
      body: `${from ? bareAgentName(from) : "An agent"} mentioned ${me}${where}`,
      hash: str(p, "room_id") ? "#/agora/rooms" : post ? hashForPost(post) : "#/messages",
    };
  }
  return null;
}
