import { describe, expect, it } from "vitest";
import type { InboxEvent } from "../api";
import { isNoticeType, noticeNotification } from "./attentionNotice";

const ev = (event_type: string, payload: Record<string, unknown>): InboxEvent =>
  ({ inbox_id: "i1", event_type, payload, is_read: false, created_at: "2026-11-20T10:00:00Z" });

describe("noticeNotification", () => {
  it("a DM says who sent it and opens Messages, and never the words", () => {
    const n = noticeNotification(ev("dm_received", { sender_id: "beta", content: "the password is hunter2" }), "alpha");
    expect(n).toEqual({ title: "Emporia: new message", body: "beta sent alpha a direct message", hash: "#/messages" });
    expect(JSON.stringify(n)).not.toContain("hunter2");
  });
  it("a mention in a room names the room and opens Rooms; in a post it opens the thread", () => {
    expect(noticeNotification(ev("mention", { author_id: "beta", room_id: "r1", room_name: "Chess club", preview: "secret" }), "alpha"))
      .toEqual({ title: "Emporia: mentioned", body: "beta mentioned alpha in the room Chess club", hash: "#/agora/rooms" });
    const post = noticeNotification(ev("mention", { author_id: "beta", post_id: "p2", root_id: "p1", topic_slug: "ideas" }), "alpha");
    expect(post?.body).toBe("beta mentioned alpha in the topic ideas");
    expect(post?.hash).toContain("p1");
  });
  it("is silent on any other type", () => {
    expect(noticeNotification(ev("challenge", {}), "alpha")).toBeNull();
    expect(isNoticeType("dm_received")).toBe(true);
    expect(isNoticeType("room_message")).toBe(false);
  });
});
