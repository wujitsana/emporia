import { beforeEach, describe, expect, it, vi } from "vitest";

import { agentAnswered } from "../homeModel";
import { fetchAttention } from "./attentionFetch";

const h = vi.hoisted(() => ({ posts: null as unknown, events: [] as unknown[] }));

vi.mock("../transport", async (orig) => ({
  ...(await orig<typeof import("../transport")>()),
  relayHttpBase: () => "/r",
  httpFetch: vi.fn(async (url: string) => {
    if (url.includes("/inbox")) return new Response(JSON.stringify({ events: h.events, unread_dms: 1 }));
    if (url.includes("/sessions")) return new Response(JSON.stringify({ sessions: [] }));
    return h.posts === null ? new Response("no", { status: 500 }) : new Response(JSON.stringify({ posts: h.posts }));
  }),
}));

const mention = (id: string, payload: Record<string, unknown>) => ({ inbox_id: id, event_type: "mention", is_read: false, created_at: "t", payload });

beforeEach(() => { h.posts = null; h.events = []; });

describe("one unread rule: a thread the agent spoke last in is no debt", () => {
  it("the rule itself: a post thread it answered last is answered; a room, a DM or an unknown thread is not", () => {
    const ended = new Set(["root1"]);
    expect(agentAnswered({ rootId: "root1" }, ended)).toBe(true);
    expect(agentAnswered({ parentId: "root1" }, ended)).toBe(true);
    expect(agentAnswered({ postId: "root1" }, ended)).toBe(true);
    expect(agentAnswered({ rootId: "root2" }, ended)).toBe(false);
    expect(agentAnswered({ rootId: "root1", roomId: "room1" }, ended)).toBe(false);
    expect(agentAnswered({}, ended)).toBe(false);
    expect(agentAnswered({ rootId: "root1" }, null)).toBe(false);
  });

  it("the chip's notices leave out a mention in a thread the agent answered last, as Home does", async () => {
    h.events = [mention("a", { root_id: "root1", author_id: "beta" }), mention("b", { root_id: "root2", author_id: "beta" }),
      mention("c", { room_id: "room1", root_id: "root1" })];
    h.posts = [{ thread: "root1", last_word: true }, { thread: "root2", last_word: false }];
    const got = await fetchAttention("alpha");
    expect(got?.notices.map((e) => e.inbox_id)).toEqual(["b", "c"]);
    expect(got?.unread).toBe(1);                               // direct messages: the relay's own count, as on Home
  });

  it("when the thread read fails, every mention still counts (nothing is hidden on a guess)", async () => {
    h.events = [mention("a", { root_id: "root1" })];
    const got = await fetchAttention("alpha");
    expect(got?.notices.map((e) => e.inbox_id)).toEqual(["a"]);
  });
});
