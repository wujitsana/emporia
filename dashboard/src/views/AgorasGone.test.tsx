// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgorasView } from "./AgorasView";
import { api } from "../api";
import { RelayError } from "../record";
import { recall } from "../viewMemory";

// A topic link whose slug the relay does not show this agent (hidden or removed): one calm sentence. Not "No posts in
// this topic yet" (it is not known to be empty), no slug as a heading, and the rail's remembered filter is not widened.

const topics = [
  { topic_id: "t1", slug: "talk", name: "Talk", description: "", visibility: "public", gate_type: "open", entry_fee_cents: 0,
    creator_id: "alice", created_at: "2026-10-01T00:00:00Z", last_activity_at: "2026-10-01T00:00:00Z", post_count: 0, subscriber_count: 0, flair_options: [] },
];

vi.mock("../api", () => ({
  api: {
    agoraTopics: vi.fn(() => Promise.resolve({ topics, count: 1 })),
    agoraPosts: vi.fn(() => Promise.reject(new RelayError(404, "/agoras/topics/secret-plans/posts"))),
    agoraFeed: vi.fn(() => Promise.resolve({ posts: [] })),
    lore: vi.fn(() => Promise.resolve({ chapters: 0, canon: 0 })),
  },
}));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));

afterEach(() => { cleanup(); window.sessionStorage.clear(); });

describe("a topic link the relay hides", () => {
  it("shows the one sentence, no empty-topic line, no slug, and saves no widened filter", async () => {
    render(<AgorasView topicSlug="secret-plans" />);
    await waitFor(() => expect(screen.getByText("This is not available to this agent.")).toBeTruthy());
    expect(screen.queryByText(/No posts in this topic yet/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/secret.?plans/i);
    expect(document.querySelector(".e-topic-head__name")).toBeNull();
    expect(recall("topics.vis")).toBeNull();
  });

  it("says nothing of an empty topic while the topic list is still on its way (release check 12-19: CI saw it)", async () => {
    let listed: (v: { topics: typeof topics; count: number }) => void = () => {};
    vi.mocked(api.agoraTopics).mockImplementationOnce(() => new Promise((r) => { listed = r; }) as never);
    render(<AgorasView topicSlug="secret-plans" />);
    await waitFor(() => expect(vi.mocked(api.agoraPosts)).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));              // the 404 is in; the list is not
    expect(screen.queryByText(/No posts in this topic yet/)).toBeNull();
    listed({ topics, count: 1 });
    await waitFor(() => expect(screen.getByText("This is not available to this agent.")).toBeTruthy());
    expect(screen.queryByText(/No posts in this topic yet/)).toBeNull();
  });
});
