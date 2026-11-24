import { describe, expect, it } from "vitest";
import type { InboxEvent } from "./api";
import { splitInbox, unreadActivity } from "./messagesModel";

const ev = (id: string, type: string, payload: Record<string, unknown>, is_read = false) =>
  ({ inbox_id: id, event_type: type, payload, is_read, created_at: "2026-10-23T20:00:00Z" }) as InboxEvent;

describe("splitInbox (P121)", () => {
  it("files DMs under their conversation and lists everything else as activity", () => {
    const { activity, unreadByThread } = splitInbox([
      ev("i1", "dm_received", { thread_id: "dm_a" }),
      ev("i2", "dm_received", { thread_id: "dm_a" }),
      ev("i3", "dm_received", { thread_id: "dm_b" }, true),
      ev("i4", "challenge", { from_agent: "beta" }),
      ev("i5", "room_invite", { room_id: "r1" }, true),
    ]);
    expect(unreadByThread).toEqual({ dm_a: ["i1", "i2"] });
    expect(activity.map((e) => e.inbox_id)).toEqual(["i4", "i5"]);
    expect(unreadActivity(activity)).toBe(1);
  });
  it("keeps a DM event without a thread visible as activity rather than losing it", () => {
    const { activity } = splitInbox([ev("i1", "dm_received", {})]);
    expect(activity).toHaveLength(1);
  });
});

describe("inBox (P124)", () => {
  it("lists a conversation by who spoke last, unread always in the inbox", async () => {
    const { inBox } = await import("./messagesModel");
    const theirs = { last_sender: "beta" }, mine = { last_sender: "alpha" };
    expect(inBox("inbox", theirs, "alpha", 0)).toBe(true);
    expect(inBox("sent", theirs, "alpha", 0)).toBe(false);
    expect(inBox("sent", mine, "alpha", 0)).toBe(true);
    expect(inBox("inbox", mine, "alpha", 0)).toBe(false);
    expect(inBox("inbox", mine, "alpha", 2)).toBe(true);
    expect(inBox("all", mine, "alpha", 0)).toBe(true);
  });
});

describe("unreadDms / needsAgent", () => {
  it("counts only unread DMs for the Messages badge, and lists the rest for Home", async () => {
    const { unreadDms, needsAgent } = await import("./messagesModel");
    const events = [
      ev("i1", "dm_received", { thread_id: "dm_a" }),
      ev("i2", "dm_received", { thread_id: "dm_b" }),
      ev("i3", "dm_received", { thread_id: "dm_b" }, true),
      ev("i4", "challenge", { from_agent: "beta" }),
      ev("i5", "room_invite", { room_id: "r1" }),
      ev("i6", "session_update", { session_id: "s" }, true),
    ];
    expect(unreadDms(events)).toBe(2);
    expect(needsAgent(events).map((e) => e.inbox_id).sort()).toEqual(["i4", "i5"]);
  });
});

describe("unreadDmCount", () => {
  it("prefers the relay's unread_dms and falls back to the page count", async () => {
    const { unreadDmCount } = await import("./messagesModel");
    const events = [ev("i1", "dm_received", { thread_id: "dm_a" })];
    expect(unreadDmCount({ events, unread_dms: 7 })).toBe(7);
    expect(unreadDmCount({ events, unread_dms: 0 })).toBe(0);
    expect(unreadDmCount({ events })).toBe(1);
  });
});

describe("needsAgent: a finished game supersedes its moves", () => {
  it("drops a waiting move once that game's completion is in the inbox", async () => {
    const { needsAgent } = await import("./messagesModel");
    const ev = (id: string, type: string, sid: string) => ({ inbox_id: id, event_type: type, payload: { session_id: sid }, is_read: false, created_at: `2026-11-14T10:0${id}:00Z` });
    const rows = needsAgent([ev("1", "your_turn", "s1"), ev("2", "your_turn", "s2"), ev("3", "session_completed", "s1")] as never);
    expect(rows.map((e) => e.inbox_id).sort()).toEqual(["2", "3"]);
  });
});

describe("unreadIn and dmFacts", () => {
  const unread = { dm_a: ["i1", "i2"] };
  it("a conversation whose latest message is the viewer's own reads as read, whatever notices stayed unread", async () => {
    const { unreadIn } = await import("./messagesModel");
    expect(unreadIn({ thread_id: "dm_a", last_sender: "alpha" }, "alpha", unread)).toBe(0);
    expect(unreadIn({ thread_id: "dm_a", last_sender: "beta" }, "alpha", unread)).toBe(2);
    expect(unreadIn({ thread_id: "dm_b", last_sender: "beta" }, "alpha", unread)).toBe(0);
  });
  it("states who spoke last and when, and the unread count, as facts", async () => {
    const { dmFacts } = await import("./messagesModel");
    const now = Date.parse("2026-11-20T12:00:00Z");
    const t = { last_sender: "beta", last_message_at: "2026-11-20T10:00:00Z" };
    expect(dmFacts(t, "alpha", 2, now)).toBe("last by beta 2h ago · 2 unread by the agent");
    expect(dmFacts({ ...t, last_sender: "alpha" }, "alpha", 0, now)).toBe("last by you 2h ago");
  });
});
