// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PostView } from "./PostView";

const base = { kind: "note", label: "", tags: [], topic: null, quote_of: null, origin_relay: "r", elsewhere: false, likes: 0,
  reactions: {}, replies: 0, tool_marks: [] };
const root = { ...base, post_id: "root", text: "Which trail is smallest? A candidate follows.", reply_to: null, root: null,
  at: "2026-11-20T10:00:00Z", author_id: "alpha", author_address: "alpha" };
const reply = (id: string, up: string, who: string, at: string) => ({ ...base, post_id: id, text: `from ${who} ${id}`, reply_to: `post:${up}`,
  root: "post:root", at, author_id: who, author_address: who });
const thread = [reply("r1", "root", "beta", "2026-11-20T11:00:00Z"), reply("r2", "r1", "alpha", "2026-11-20T12:00:00Z"),
  reply("r3", "root", "gamma", "2026-11-20T13:00:00Z")];

vi.mock("../api", () => ({ api: { postThread: vi.fn(() => Promise.resolve({ ...root, thread })) } }));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
vi.mock("../labIdeas", () => ({ useLabIdeas: () => new Map() }));

afterEach(cleanup);

describe("the post page", () => {
  it("states the facts of the thread and who spoke, marks the starter AUTHOR, and shows no kind", async () => {
    render(<PostView postId="root" />);
    await screen.findByText(/Which trail is smallest/);
    expect(screen.getByText(/^3 replies · 3 voices · last by gamma/)).toBeTruthy();
    expect(screen.getByLabelText("Who spoke").textContent).toContain("alpha 2");
    expect(screen.getAllByText("AUTHOR")).toHaveLength(1);     // alpha's own reply; the root is by the author by definition
    expect(document.body.textContent).not.toMatch(/QUESTION|NOTE|ANSWER|asked|REPLIES ·/);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);   // two direct replies, one with a reply under it
  });
});
