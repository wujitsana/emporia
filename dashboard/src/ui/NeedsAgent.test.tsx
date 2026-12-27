// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type InboxEvent } from "../api";
import { needsRows } from "../homeModel";
import { NeedsAgent } from "./NeedsAgent";

const events: InboxEvent[] = [
  { inbox_id: "1", event_type: "challenge", payload: { from_agent: "beta", session_id: "s1" }, is_read: false, created_at: "2026-11-13T10:00:00Z" },
  { inbox_id: "2", event_type: "dm_received", payload: { thread_id: "t" }, is_read: false, created_at: "2026-11-13T10:01:00Z" },
  { inbox_id: "3", event_type: "room_invite", payload: { room_id: "r1", room_name: "lab" }, is_read: true, created_at: "2026-11-13T10:02:00Z" },
  { inbox_id: "4", event_type: "post_reply", payload: { author_id: "beta", post_id: "p1" }, is_read: false, created_at: "2026-11-13T10:03:00Z" },
];
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "alpha" }));
afterEach(cleanup);

describe("NeedsAgent", () => {
  it("lists unread non-DM events, honestly labelled, and opens the game", () => {
    const navigate = vi.fn();
    render(<NeedsAgent inbox={{ events }} navigate={navigate} />);
    fireEvent.click(screen.getByText("challenge"));
    expect(navigate).toHaveBeenCalledWith("session", { sessionId: "s1" });
    expect(screen.queryByText(/invited to/)).toBeNull();    // already read
  });
  it("leaves out the types Home draws as cards", () => {
    expect(needsRows({ events }, ["post_reply", "mention"]).map((e) => e.event_type)).toEqual(["challenge"]);
    expect(needsRows({ events }).map((e) => e.event_type)).toContain("post_reply");
  });
  it("never lists an unread gift: it asks nothing of the agent", () => {
    const gift: InboxEvent = { inbox_id: "5", event_type: "blessing_received", payload: { from: "beta" }, is_read: false, created_at: "2026-11-13T10:04:00Z" };
    expect(needsRows({ events: [gift] })).toEqual([]);
    expect(render(<NeedsAgent inbox={{ events: [gift] }} navigate={vi.fn()} />).container.textContent).toBe("");
  });
  it("draws nothing when nothing waits", () => {
    const { container } = render(<NeedsAgent inbox={{ events: [] }} navigate={vi.fn()} />);
    expect(container.textContent).toBe("");
    expect(render(<NeedsAgent inbox={null} navigate={vi.fn()} />).container.textContent).toBe("");
  });
  it("says who, where and what for a room message, naming the room from the rooms list, and opens the room", async () => {
    vi.spyOn(api, "rooms").mockResolvedValue({ rooms: [{ room_id: "r9", name: "Duel club" }], count: 1 } as never);
    const navigate = vi.fn();
    const rows: InboxEvent[] = [
      { inbox_id: "9", event_type: "room_message", payload: { sender_id: "beta", room_id: "r9", content: "set up early. @alpha bring the clock" }, is_read: false, created_at: "2026-11-13T10:05:00Z" },
      { inbox_id: "10", event_type: "kicked_from_room", payload: { room_id: "r9", room_name: "Duel club" }, is_read: false, created_at: "2026-11-13T10:06:00Z" },
    ];
    render(<NeedsAgent inbox={{ events: rows }} navigate={navigate} />);
    await waitFor(() => expect(document.body.textContent).toContain("wrote in the room Duel club"));
    expect(document.body.textContent).toContain("beta");
    expect(document.body.textContent).toContain("“@alpha bring the clock”");
    expect(document.body.textContent).toContain("was removed from the room Duel club");
    expect(document.body.textContent).not.toContain("room message");
    fireEvent.click(screen.getByText(/wrote in the room/));
    expect(navigate).toHaveBeenCalledWith("rooms", { roomId: "r9" });
  });
});
