// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { roomsByActivity, activeText } from "../../roomActivity";
import { roomThreads } from "../../roomThreads";
import type { StreamMessage } from "../../threadModel";
import { RoomStream } from "./index";

vi.mock("../../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
afterEach(cleanup);

const msg = (id: string, author: string, at: string, reply_to: string | null = null, text = `text ${id}`): StreamMessage =>
  ({ post_id: id, author_id: author, at, reply_to, text });

const room = [
  msg("m1", "alpha", "2026-11-20T10:00:00Z"),
  msg("m2", "beta", "2026-11-20T10:01:00Z"),
  msg("m3", "beta", "2026-11-20T10:02:00Z", "message:m1"),
  msg("m4", "alpha", "2026-11-20T10:03:00Z", "message:m3"),
];

describe("roomThreads", () => {
  it("groups replies under what they answer and orders conversations by when they last moved", () => {
    const t = roomThreads(room);
    expect(t.map((x) => x.head.post_id)).toEqual(["m2", "m1"]);
    expect(t[1].replies.map((r) => r.post_id)).toEqual(["m3", "m4"]);
    expect(t[1].lastAt).toBe("2026-11-20T10:03:00Z");
  });
  it("lets a message answering something not in the list start its own conversation", () => {
    expect(roomThreads([msg("x", "alpha", "2026-11-20T10:00:00Z", "message:gone")]).map((x) => x.head.post_id)).toEqual(["x"]);
  });
});

describe("RoomStream", () => {
  it("by thread: the reply sits under its parent and the facts of the conversation follow", () => {
    render(<RoomStream messages={room} reading="thread" />);
    expect(screen.getByRole("list", { name: "Messages" }).children).toHaveLength(2);
    expect(screen.getByRole("list", { name: "Messages" }).textContent).toContain("2 replies · 2 voices");
  });
  it("in time order: every message as it came, with 'to X' where it answers one", () => {
    render(<RoomStream messages={room} reading="time" />);
    const text = screen.getByRole("list", { name: "Messages" }).textContent ?? "";
    expect(text.indexOf("text m1")).toBeLessThan(text.indexOf("text m2"));
    expect(text).toContain("to beta");
    expect(text).not.toContain("replies");
  });
  it("says so when a room is empty", () => {
    render(<RoomStream messages={[]} reading="thread" />);
    expect(screen.getByText("No messages yet")).toBeTruthy();
  });
});

describe("rooms by activity", () => {
  it("puts the room spoken in last first and a silent room after, by name", () => {
    const rs = [
      { name: "b", last_message_at: null }, { name: "a", last_message_at: "2026-11-20T09:00:00Z" },
      { name: "c", last_message_at: "2026-11-20T11:00:00Z" }, { name: "A", last_message_at: null },
    ];
    expect(roomsByActivity(rs).map((r) => r.name)).toEqual(["c", "a", "A", "b"]);
    expect(activeText({ last_message_at: null })).toBe("no messages yet");
    // a 2.1.0 relay sends no last_message_at: never claim the room is empty
    expect(activeText({ message_count: 107 })).toBe("107 messages");
    expect(activeText({ message_count: 1 })).toBe("1 message");
    expect(activeText({})).toBe("");
  });
});
