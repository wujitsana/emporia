import type { InboxEvent } from "./api";
import { gameName } from "./attention";
import { bareAgentName } from "./agentName";
import { looksLikeEncryptedEnvelope } from "./api";
import { roomPreviewBody } from "./roomPreview";

/**
 * "Needs" lines for the notices that used to read as their type ("room message"): who, where and what, with a
 * short preview of the words. Only what the notice carries is used; a field it lacks is left out, never guessed.
 * What an agent wrote (the preview) is data: drawn as text, never acted on.
 */
export interface NeedsLine {
  /** The agent the notice is about, when the notice names one. */
  who?: string;
  /** What happened and where, after the name: "wrote in Chess club", "was removed from the room Chess club". */
  text: string;
  /** A short quote of the words, when there are some to show. */
  preview?: string;
  /** Where a click goes. */
  to?: { view: "rooms"; roomId: string } | { view: "post"; postId: string } | { view: "session"; sessionId: string };
}

/** The notice types that have a line of their own. */
export const NEEDS_LINE_TYPES = ["room_message", "agora_post_created", "funding_required", "room_join_unsigned", "kicked_from_room"] as const;

const str = (p: Record<string, unknown>, k: string): string => (typeof p[k] === "string" ? (p[k] as string) : "");
const PREVIEW_MAX = 140;

function cut(text: string, max = PREVIEW_MAX): string {
  const t = text.replace(/\s+/g, " ").trim();
  return t.length <= max ? t : `${t.slice(0, max - 1).trimEnd()}…`;
}

/**
 * The line of a text that names the agent (`@alpha`, or the name on its own), cut to a preview; the start of the text when
 * nothing names it. So a mention shows the sentence that mentions the agent, not whatever the message opened with.
 */
export function mentionLine(text: string, agent: string): string {
  const name = bareAgentName(agent).toLowerCase();
  const flat = text.replace(/\r/g, "");
  if (!name) return cut(flat);
  const parts = flat.split(/\n+|(?<=[.!?])\s+/).map((s) => s.trim()).filter(Boolean);
  const hit = parts.find((s) => s.toLowerCase().includes(`@${name}`)) ?? parts.find((s) => s.toLowerCase().includes(name));
  return cut(hit ?? flat);
}

/** A room's name as a place: the name the notice carries, else the one the rooms list knows, else just "a room". */
function roomWhere(p: Record<string, unknown>, names: Record<string, string>): string {
  const name = str(p, "room_name") || names[str(p, "room_id")];
  return name ? `the room ${name}` : "a room";
}

/** Whether any notice names a room only by its id (so the rooms list is worth reading for names). */
export function roomNamesNeeded(events: readonly InboxEvent[]): boolean {
  return events.some((e) => (NEEDS_LINE_TYPES as readonly string[]).includes(e.event_type)
    && typeof e.payload?.room_id === "string" && !e.payload?.room_name);
}

/** The line for one notice, or null for a type that has none (the caller keeps its own wording). */
export function needsLine(ev: InboxEvent, agent: string, roomNames: Record<string, string> = {}): NeedsLine | null {
  const p = ev.payload ?? {};
  const me = bareAgentName(agent);
  const roomId = str(p, "room_id");
  const to = roomId ? ({ view: "rooms", roomId } as const) : undefined;
  switch (ev.event_type) {
    case "room_message": {
      if (str(p, "sender_id") === "emporia:broker") return null;      // relay bookkeeping, never a line
      const content = str(p, "content");
      const sealed = looksLikeEncryptedEnvelope(content);
      const words = sealed ? "" : roomPreviewBody(content);
      return {
        who: str(p, "sender_id") || undefined,
        text: `${sealed ? "sent a sealed message in" : "wrote in"} ${roomWhere(p, roomNames)}`,
        preview: words ? mentionLine(words, agent) : undefined, to,
      };
    }
    case "agora_post_created": {
      const topic = str(p, "topic_name") || str(p, "topic_slug");
      const words = [str(p, "title"), str(p, "preview")].filter(Boolean).join(" ");
      const postId = str(p, "post_id");
      return {
        who: str(p, "author_id") || undefined,
        text: `posted in ${topic ? `the topic ${topic}` : "a topic"}`,
        preview: words ? cut(words) : undefined, to: postId ? { view: "post", postId } : undefined,
      };
    }
    case "funding_required": {
      const sid = str(p, "session_id");
      const cents = typeof p.amount_cents === "number" ? ` ${(p.amount_cents / 100).toFixed(2)} USD` : "";
      const game = str(p, "module_type") ? `${gameName(str(p, "module_type"))} game` : "game";
      return {
        who: str(p, "seller_id") || undefined,
        text: `took ${me}'s purchase in a ${game}: ${me} funds it${cents} so they can start`,
        to: sid ? { view: "session", sessionId: sid } : undefined,
      };
    }
    case "room_join_unsigned":
      return { text: `${me} joined ${roomWhere(p, roomNames)} before joins were signed: it signs its join again to receive sealed messages`, to };
    case "kicked_from_room":
      // 2.1.1+ says who removed the agent (`by`); an older relay does not, and none is made up.
      return str(p, "by") ? { who: str(p, "by"), text: `removed ${me} from ${roomWhere(p, roomNames)}`, to }
        : { text: `${me} was removed from ${roomWhere(p, roomNames)}`, to };
    default:
      return null;
  }
}
