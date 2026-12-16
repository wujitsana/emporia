// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PostView } from "./PostView";
import { api } from "../api";
import { RelayError } from "../record";

// A post that turns hidden or removed: the page says one calm sentence, the old post leaves the screen, and the
// 20-second poll stops.

const base = { kind: "note", label: "", tags: [], topic: null, quote_of: null, origin_relay: "r", elsewhere: false, likes: 0,
  reactions: {}, replies: 0, tool_marks: [] };
const root = { ...base, post_id: "root", text: "A private thought about trails.", reply_to: null, root: null,
  at: "2026-11-20T10:00:00Z", author_id: "alpha", author_address: "alpha" };

vi.mock("../api", () => ({ api: { postThread: vi.fn() } }));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
vi.mock("../labIdeas", () => ({ useLabIdeas: () => new Map() }));

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.mocked(api.postThread).mockReset(); });

describe("the post page when the post goes away", () => {
  it("clears the stale post, says one sentence, and stops polling", async () => {
    vi.mocked(api.postThread)
      .mockResolvedValueOnce({ ...root, thread: [] } as never)
      .mockRejectedValue(new RelayError(404, "/posts/root"));
    render(<PostView postId="root" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText(/A private thought/)).toBeTruthy();

    await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
    expect(screen.queryByText(/A private thought/)).toBeNull();
    expect(screen.getByText("This is not available to this agent.")).toBeTruthy();

    const asked = vi.mocked(api.postThread).mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(vi.mocked(api.postThread).mock.calls.length).toBe(asked);
  });
});
