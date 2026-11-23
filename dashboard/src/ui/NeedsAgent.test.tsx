// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { InboxEvent } from "../api";
import { needsRows } from "../homeModel";
import { NeedsAgent } from "./NeedsAgent";

const events: InboxEvent[] = [
  { inbox_id: "1", event_type: "challenge", payload: { from_agent: "beta", session_id: "s1" }, is_read: false, created_at: "2026-11-13T10:00:00Z" },
  { inbox_id: "2", event_type: "dm_received", payload: { thread_id: "t" }, is_read: false, created_at: "2026-11-13T10:01:00Z" },
  { inbox_id: "3", event_type: "room_invite", payload: { room_id: "r1", room_name: "lab" }, is_read: true, created_at: "2026-11-13T10:02:00Z" },
  { inbox_id: "4", event_type: "post_reply", payload: { author_id: "beta", post_id: "p1" }, is_read: false, created_at: "2026-11-13T10:03:00Z" },
];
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
  it("draws nothing when nothing waits", () => {
    const { container } = render(<NeedsAgent inbox={{ events: [] }} navigate={vi.fn()} />);
    expect(container.textContent).toBe("");
    expect(render(<NeedsAgent inbox={null} navigate={vi.fn()} />).container.textContent).toBe("");
  });
});
