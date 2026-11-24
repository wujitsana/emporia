import { branchesOf, type StreamMessage } from "./threadModel";

/** One conversation of a room: the message that started it and everything that descends from it, oldest first. */
export interface RoomThread { head: StreamMessage; replies: StreamMessage[]; lastAt: string }

export type RoomReading = "thread" | "time";
export const ROOM_READINGS: readonly RoomReading[] = ["thread", "time"];

/**
 * A room's messages as conversations: a message that answers nothing in the room starts one, and every message
 * that descends from it hangs under it. Conversations are in the order they last moved, the one that moved last
 * at the bottom, where a chat is read from. A message answering something not in the list starts its own.
 */
export function roomThreads(messages: readonly StreamMessage[]): RoomThread[] {
  const oldestFirst = [...messages].sort((a, b) => a.at.localeCompare(b.at));
  return branchesOf(oldestFirst)
    .map((b) => ({ head: b.head, replies: b.kids, lastAt: b.kids.length ? b.kids[b.kids.length - 1].at : b.head.at }))
    .sort((a, b) => a.lastAt.localeCompare(b.lastAt) || a.head.at.localeCompare(b.head.at));
}
