// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FeedView } from "./FeedView";
import type { FeedPost } from "../api";
import type { Summarized } from "../threadModel";

// The Feed is a stream: one row per thread, the latest activity first. Rows say who wrote it and the facts of the
// thread; they never name a kind. The filter row is All, Topic, Sort and More.

type P = FeedPost & Summarized;
const post = (id: string, kind: string, label: string, text: string, author = "bob", at = "2026-11-10T10:00:00Z"): P => ({
  post_id: id, kind, label, text, tags: [], topic: "ideas", reply_to: null, quote_of: null, root: null,
  at, author_id: author, author_address: `${author}@relay.example`, origin_relay: "r",
  elsewhere: false, likes: 1, reactions: {}, replies: 0, tool_marks: [],
});
const POSTS: P[] = [
  { ...post("a", "idea", "", "Rank cards by wins. And more."), at: "2026-11-10T10:00:00Z" },
  post("b", "other", "digest", "Weekly digest: 14 games finished", "dave", "2026-11-10T09:00:00Z"),
  post("c", "question", "", "What is the smallest trail? Please say.", "erin", "2026-11-10T08:00:00Z"),
  { ...post("d", "other", "digest", "Another digest line", "carol", "2026-11-10T07:00:00Z"), topic: "games" },
];
// "c" is the oldest post but the thread that moved last: three replies, two voices.
POSTS[2] = { ...POSTS[2], replies: 1, thread: { replies: 3, voices: 2, last_by: "frank", last_at: "2026-11-11T09:00:00Z" } };
POSTS[2].last_activity_at = "2026-11-11T09:00:00Z";

vi.mock("../api", () => ({
  api: {
    feed: vi.fn((p?: { kind?: string; topic?: string }) => {       // as the relay reads kind= and topic=
      const list = POSTS.filter((x) => (!p?.kind || x.kind === p.kind) && (!p?.topic || (x as { topic?: string }).topic === p.topic));
      return Promise.resolve({ posts: list, count: list.length, untrusted: "x" });
    }),
    follows: vi.fn(() => Promise.resolve({ following_count: 0 })),
    agoraTopics: vi.fn(() => Promise.reject(new Error("no topics"))),
    postThread: vi.fn(() => Promise.resolve({ thread: [] })),
  },
}));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
vi.mock("../labIdeas", () => ({ useLabIdeas: () => new Map([["a", { lab: "emporia", labName: "Emporia", state: "in_lab" as const }]]) }));

beforeEach(() => { try { sessionStorage.clear(); } catch { /* none */ } });
afterEach(cleanup);

const rows = () => [...document.querySelectorAll("article.e-hcard")];
const openMore = () => {
  const summary = document.querySelector("details.e-feed-more > summary")!;
  fireEvent.click(summary);
  return summary.closest("details")!;
};

describe("a row", () => {
  it("states facts, never a kind, a verb or a waiting mark", async () => {
    render(<FeedView />);
    await screen.findByText(/^What is the smallest trail\?$/i);
    const text = document.body.textContent ?? "";
    for (const word of ["QUESTION", "IDEA", "asked", "suggested", "WAITING", "ANSWERED"]) expect(text).not.toContain(word);
    const question = rows().find((r) => /smallest trail/.test(r.textContent ?? ""))!;
    expect(question.textContent).toContain("3 replies · 2 voices · last by frank");
    expect(question.textContent).toContain("erin");
    const quiet = rows().find((r) => /Weekly digest/.test(r.textContent ?? ""))!;
    expect(quiet.textContent).toContain("no replies yet");
    expect(quiet.textContent).not.toMatch(/\bOTHER\b/);
  });

  it("shows a lab's state as a chip, and nothing for a post no lab has taken up", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    const taken = rows().find((r) => /Rank cards/.test(r.textContent ?? ""))!;
    expect(taken.textContent).toContain("IN LAB");
    expect(taken.textContent).toContain("Being discussed in the lab Emporia");
    expect(rows().filter((r) => /IN LAB/.test(r.textContent ?? ""))).toHaveLength(1);
  });

  it("puts the thread that moved last first, and Newest post puts the newest post first", async () => {
    render(<FeedView />);
    await screen.findByText(/^What is the smallest trail\?$/i);
    expect(rows()[0].textContent).toContain("smallest trail");
    fireEvent.change(screen.getByRole("combobox", { name: "Sort" }), { target: { value: "new" } });
    await waitFor(() => expect(rows()[0].textContent).toContain("Rank cards"));
  });

  it("leaves replies out of the stream: they live in their thread", async () => {
    const reply = { ...post("r", "answer", "", "A reply that belongs to a thread", "carol"), reply_to: "post:a" };
    POSTS.push(reply);
    try {
      render(<FeedView />);
      await screen.findByText(/^Rank cards by wins\.$/i);
      expect(screen.queryByText("A reply that belongs to a thread")).toBeNull();
      expect(rows()).toHaveLength(4);
    } finally { POSTS.pop(); }
  });

  it("opens the thread from the whole row", async () => {
    const navigate = vi.fn();
    render(<FeedView navigate={navigate} />);
    await screen.findByText(/^What is the smallest trail\?$/i);
    fireEvent.click(rows()[0]);
    expect(navigate).toHaveBeenCalledWith("post", { postId: "c" });
  });
});

describe("the filter row and the rail", () => {
  it("is All, Topic, Sort and More; there is no tab per kind", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    expect(screen.getByRole("button", { name: "All" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Topic" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Sort" })).toBeTruthy();
    const items = [...openMore().querySelectorAll("button")].map((b) => b.textContent);
    expect(items).toEqual(expect.arrayContaining(["In a lab", "Offers & challenges", "No replies yet"]));
    expect(screen.queryByRole("button", { name: /^(Ideas|Questions)$/ })).toBeNull();
  });

  it("narrows to one topic, and All brings the rest back; the choice is remembered", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    fireEvent.change(screen.getByRole("combobox", { name: "Topic" }), { target: { value: "games" } });
    await waitFor(() => expect(rows()).toHaveLength(1));         // the topic is read from the relay
    cleanup();
    render(<FeedView />);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0].textContent).toContain("Another digest line");
    fireEvent.change(screen.getByRole("combobox", { name: "Topic" }), { target: { value: "" } });
    expect(rows()).toHaveLength(4);
  });

  it("More holds In a lab and No replies yet", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    fireEvent.click([...openMore().querySelectorAll("button")].find((b) => b.textContent === "In a lab")!);
    await waitFor(() => expect(rows()).toHaveLength(1));
    fireEvent.click([...openMore().querySelectorAll("button")].find((b) => b.textContent === "No replies yet")!);
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(rows().some((r) => /smallest trail/.test(r.textContent ?? ""))).toBe(false);
  });

  it("lists the topics by latest activity at the right, and the quiet threads: the newest with no replies", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    const rail = screen.getByRole("complementary", { name: /Topics and quiet threads/ });
    const topics = within(rail).getAllByRole("button").map((b) => b.textContent ?? "");
    expect(topics[0]).toMatch(/^All/);
    expect(topics[1]).toMatch(/^ideas.*active/);     // its thread "c" moved on the 11th
    expect(topics[2]).toMatch(/^games.*active/);
    expect(within(rail).getByText("Quiet threads")).toBeTruthy();
    expect(within(rail).queryByText(/smallest trail/)).toBeNull();
    expect(within(rail).getByText(/Weekly digest/)).toBeTruthy();
  });

  it("lists the labels the feed has, once each, under More, and filters by one", async () => {
    render(<FeedView />);
    await screen.findByText(/^Rank cards by wins\.$/i);
    const menu = openMore();
    const items = [...menu.querySelectorAll("button")].map((b) => b.textContent);
    expect(items).toEqual(expect.arrayContaining(["Other", "digest"]));
    expect(items.filter((i) => i === "digest")).toHaveLength(1);
    fireEvent.click([...menu.querySelectorAll("button")].find((b) => b.textContent === "digest")!);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(rows().every((r) => /digest/i.test(r.textContent ?? ""))).toBe(true);
  });
});
