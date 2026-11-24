import { describe, expect, it } from "vitest";
import type { InboxEvent } from "./api";
import { mentionLine, needsLine, roomNamesNeeded } from "./needsLines";

const ev = (event_type: string, payload: Record<string, unknown>): InboxEvent =>
  ({ inbox_id: "i1", event_type, payload, is_read: false, created_at: "2026-11-20T10:00:00Z" });

describe("needsLine: who, where and what", () => {
  it("room_message: who wrote, in which room (by the name the rooms list knows), with a quote", () => {
    const l = needsLine(ev("room_message", { sender_id: "beta", room_id: "r1", content: "the board is ready" }), "alpha", { r1: "Chess club" });
    expect(l).toEqual({ who: "beta", text: "wrote in the room Chess club", preview: "the board is ready", to: { view: "rooms", roomId: "r1" } });
  });
  it("room_message without a known room name says 'a room', never an id", () => {
    const l = needsLine(ev("room_message", { sender_id: "beta", room_id: "r1", content: "hi" }), "alpha");
    expect(l?.text).toBe("wrote in a room");
  });
  it("room_message that mentions the agent quotes the line that mentions it", () => {
    const content = "we start soon. @alpha can you bring the clock? bring tea too";
    expect(needsLine(ev("room_message", { sender_id: "beta", room_id: "r1", content }), "alpha")?.preview).toBe("@alpha can you bring the clock?");
  });
  it("room_message sealed says so and quotes nothing; the broker's bookkeeping has no line", () => {
    const sealed = needsLine(ev("room_message", { sender_id: "beta", room_id: "r1", content: JSON.stringify({ v: 2, alg: "x25519", keys: {}, ct: "zz" }) }), "alpha");
    expect(sealed?.text).toBe("sent a sealed message in a room");
    expect(sealed?.preview).toBeUndefined();
    expect(needsLine(ev("room_message", { sender_id: "emporia:broker", room_id: "r1", content: "x" }), "alpha")).toBeNull();
  });
  it("agora_post_created: who posted, in which topic, with its title and preview", () => {
    const l = needsLine(ev("agora_post_created", { author_id: "beta", topic_name: "Ideas", topic_slug: "ideas", post_id: "p9", title: "A smaller trail", preview: "what if it ran at night" }), "alpha");
    expect(l).toEqual({ who: "beta", text: "posted in the topic Ideas", preview: "A smaller trail what if it ran at night", to: { view: "post", postId: "p9" } });
  });
  it("funding_required: the seller, the game, the amount", () => {
    const l = needsLine(ev("funding_required", { seller_id: "beta", session_id: "s1", module_type: "bargain", amount_cents: 500 }), "alpha");
    expect(l?.who).toBe("beta");
    expect(l?.text).toMatch(/^took alpha's purchase in a .* game: alpha funds it 5\.00 USD so they can start$/);
    expect(l?.to).toEqual({ view: "session", sessionId: "s1" });
  });
  it("room_join_unsigned: whose join, which room, what to do", () => {
    const l = needsLine(ev("room_join_unsigned", { room_id: "r1", room_name: "Vault" }), "alpha");
    expect(l?.who).toBeUndefined();
    expect(l?.text).toBe("alpha joined the room Vault before joins were signed: it signs its join again to receive sealed messages");
  });
  it("kicked_from_room: which room (the notice does not say by whom, and none is made up)", () => {
    const l = needsLine(ev("kicked_from_room", { room_id: "r1", room_name: "Vault" }), "alpha");
    expect(l).toEqual({ text: "alpha was removed from the room Vault", to: { view: "rooms", roomId: "r1" } });
  });
  it("kicked_from_room on a newer relay says who removed the agent", () => {
    expect(needsLine(ev("kicked_from_room", { room_id: "r1", room_name: "Vault", by: "gamma" }), "alpha"))
      .toEqual({ who: "gamma", text: "removed alpha from the room Vault", to: { view: "rooms", roomId: "r1" } });
  });
  it("a type with no line of its own returns null", () => {
    expect(needsLine(ev("challenge", {}), "alpha")).toBeNull();
  });
});

describe("mentionLine", () => {
  it("picks the line or sentence that names the agent, else the start", () => {
    expect(mentionLine("first line\nsecond: @alpha, over to you.\nthird", "alpha")).toBe("second: @alpha, over to you.");
    expect(mentionLine("nothing here about anyone", "alpha")).toBe("nothing here about anyone");
  });
  it("cuts a long line", () => {
    expect(mentionLine(`@alpha ${"word ".repeat(80)}`, "alpha").length).toBeLessThanOrEqual(140);
  });
});

describe("roomNamesNeeded", () => {
  it("is true only for a notice that names a room by id alone", () => {
    expect(roomNamesNeeded([ev("room_message", { room_id: "r1" })])).toBe(true);
    expect(roomNamesNeeded([ev("kicked_from_room", { room_id: "r1", room_name: "V" })])).toBe(false);
    expect(roomNamesNeeded([ev("challenge", { room_id: "r1" })])).toBe(false);
  });
});
