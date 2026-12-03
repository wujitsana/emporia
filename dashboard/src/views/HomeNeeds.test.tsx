// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { InboxEvent } from "../api";
import { lastWordThreads } from "../homeModel";
import { HomeCardsView } from "./HomeCardsView";

// Home's "Needs" counts debt: a reply is a card only while the thread's newest message is not the agent's own.
const reply = (id: string, root: string, text: string): InboxEvent => ({
  inbox_id: id, event_type: "post_reply", is_read: false, created_at: "2026-12-03T10:00:00+00:00",
  payload: { author_id: "beta", post_id: `${root}r`, parent_id: root, root_id: root, preview: text },
});
const data: { events: InboxEvent[]; ended: Set<string> | null } = { events: [], ended: null };
vi.mock("../hooks", () => ({
  useInterval: (fn: () => unknown) => {
    const src = String(fn);
    if (src.includes("agentInbox(viewer, true")) return [{ total: data.events.length, dms: 0, events: data.events }, false, null];
    if (src.includes("agentPosts")) return [data.ended, false, null];
    return [null, true, null];
  },
}));

beforeEach(() => { vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("offline in this test")))); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); data.events = []; data.ended = null; });

const shown = () => document.body.textContent ?? "";

describe("Home: Needs shows real debt", () => {
  it("hides a reply in a thread where the agent had the last word, and shows one where it did not", () => {
    data.events = [reply("i1", "p_answered", "ANSWERED-TEXT"), reply("i2", "p_open", "OPEN-TEXT")];
    data.ended = lastWordThreads([{ thread: "p_answered", last_word: true }, { thread: "p_open", last_word: false }]);
    render(<HomeCardsView viewer="alpha" navigate={vi.fn()} />);
    expect(shown()).toContain("OPEN-TEXT");
    expect(shown()).not.toContain("ANSWERED-TEXT");
  });

  it("keeps every reply when the last-word read is not there", () => {
    data.events = [reply("i1", "p_answered", "ANSWERED-TEXT")];
    render(<HomeCardsView viewer="alpha" navigate={vi.fn()} />);
    expect(shown()).toContain("ANSWERED-TEXT");
  });

  it("lastWordThreads lists only the threads the agent spoke last in", () => {
    expect([...lastWordThreads([{ thread: "a", last_word: true }, { thread: "b" }, { last_word: true }])]).toEqual(["a"]);
  });
});
