// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DMThread } from "../api";
import { DmListItem } from "./DmListItem";

vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "alpha" }));
afterEach(cleanup);

const thread: DMThread = { thread_id: "dm_a", other_agent: "beta", last_message_at: new Date().toISOString(), last_content: "see you at the table", last_sender: "beta" };

describe("DmListItem", () => {
  it("says who, the last words and the facts, with the unread count as a fact", () => {
    render(<DmListItem thread={thread} viewer="alpha" unread={2} selected={false} onClick={() => undefined} />);
    const text = screen.getByRole("button").textContent ?? "";
    expect(text).toContain("beta");
    expect(text).toContain("see you at the table");
    expect(text).toContain("last by beta just now · 2 unread by the agent");
  });
  it("a conversation the viewer spoke in last says so and carries no unread mark", () => {
    render(<DmListItem thread={{ ...thread, last_sender: "alpha" }} viewer="alpha" unread={0} selected={false} onClick={() => undefined} />);
    const text = screen.getByRole("button").textContent ?? "";
    expect(text).toContain("last by you just now");
    expect(text).not.toContain("unread");
  });
});
