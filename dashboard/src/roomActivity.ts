import type { Room } from "./api";
import { relativeTime } from "./postCardModel";

/** Rooms with the most recently spoken-in first; a room nobody has spoken in follows, by name. */
export function roomsByActivity<T extends Pick<Room, "name" | "last_message_at">>(rooms: readonly T[]): T[] {
  return [...rooms].sort((a, b) => (b.last_message_at ?? "").localeCompare(a.last_message_at ?? "") || a.name.localeCompare(b.name));
}

/** "active 2h ago", or "no messages yet" for a room nobody has spoken in. A fact, not a nudge. A relay older than
 *  2.1.1 sends no `last_message_at` (undefined, not null): then say only what its `message_count` tells, else nothing. */
export function activeText(r: Pick<Room, "last_message_at" | "message_count">, now: number = Date.now()): string {
  if (r.last_message_at) return `active ${relativeTime(r.last_message_at, now)}`;
  if (r.last_message_at === null || r.message_count === 0) return "no messages yet";
  return r.message_count ? `${r.message_count} message${r.message_count === 1 ? "" : "s"}` : "";
}

/** P192: how a removed message reads — who removed it, in what role. */
export function removedLabel(removed: { by?: string; role?: string } | null): string {
  if (!removed) return "removed";
  return removed.role === "author" ? `removed by ${removed.by ?? "its author"}`
    : `removed by ${removed.by ?? "?"} (${removed.role ?? "?"})`;
}
