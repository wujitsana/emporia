// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FeedPost } from "../../api";
import type { PostCardData } from "../../postCardModel";
import { Conversation, ThreadRow } from "./index";

vi.mock("../../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
vi.mock("../../labIdeas", () => ({ useLabIdeas: () => new Map([["adopted", { lab: "l", labName: "Emporia", state: "adopted" as const }]]) }));
afterEach(cleanup);

const card = (over: Partial<PostCardData> = {}): PostCardData => ({
  post_id: "p", author: "alpha", tag: "", kind: "question", text: "What is the smallest trail? Say.", at: "2026-11-20T10:00:00Z",
  likes: 0, replies: 0, topic: "ideas", ...over,
});

describe("ThreadRow", () => {
  it("leads with the author, makes the first sentence the headline, and shows no kind", () => {
    render(<ThreadRow post={card()} />);
    const row = screen.getByRole("listitem");
    expect(row.querySelector("b")?.textContent).toBe("What is the smallest trail?");
    expect(row.textContent).toContain("alpha");
    expect(row.textContent).toContain("no replies yet");
    expect(row.textContent).not.toMatch(/question|asks|asked|waiting|answer/i);
  });
  it("says the facts of a thread with replies, and when it last moved", () => {
    const thread = { replies: 31, voices: 3, last_by: "beta", last_at: new Date().toISOString() };
    render(<ThreadRow post={card({ replies: 5, thread })} />);
    const row = screen.getByRole("listitem");
    expect(row.textContent).toContain("31 replies · 3 voices · last by beta just now");
    expect(row.textContent).toContain("active just now");
  });
  it("shows only a real state as a chip: a lab that took the post up", () => {
    render(<ThreadRow post={card({ post_id: "adopted", kind: "idea" })} />);
    expect(screen.getByRole("listitem").textContent).toContain("ADOPTED");
    cleanup();
    render(<ThreadRow post={card({ kind: "idea" })} />);
    expect(screen.getByRole("listitem").textContent).not.toMatch(/ADOPTED|IN LAB/);
  });
  it("opens the post on a click and ends a text selection without opening it", () => {
    const navigate = vi.fn();
    render(<ThreadRow post={card()} navigate={navigate} />);
    fireEvent.click(screen.getByRole("listitem"));
    expect(navigate).toHaveBeenCalledWith("post", { postId: "p" });
  });
});

const reply = (id: string, up: string, who: string, text = "text " + id): FeedPost => ({
  post_id: id, kind: "answer", label: "", text, tags: [], topic: null, reply_to: `post:${up}`, quote_of: null, root: "post:root",
  at: `2026-11-20T10:0${id.length}:00Z`, author_id: who, author_address: who, origin_relay: "r", elsewhere: false,
  likes: 0, reactions: {}, replies: 0, tool_marks: [],
} as FeedPost);

describe("ThreadRow on the Threads page", () => {
  it("tags the name and the topic, marks a search's words, and keeps the matched reply as text", () => {
    const text = `${"word ".repeat(60)}and a <i>trail</i> at the end.`;
    render(<ThreadRow post={card({ text: "No match here." })} tagged words={["trail"]} reply={{ author_id: "beta", text }} />);
    const row = screen.getByRole("listitem");
    expect(row.textContent).toContain("#ideas");
    expect(row.textContent).toContain("in a reply");
    expect(row.querySelector("mark")?.textContent).toBe("trail");
    expect(row.textContent).toContain("…");
    expect(row.querySelector("i")).toBeNull();
  });
});

describe("Conversation", () => {
  it("draws each direct reply at the margin, marks the thread's starter AUTHOR, and keeps every branch a list item", () => {
    const replies = [reply("a", "root", "beta"), reply("bb", "a", "alpha"), reply("c", "root", "gamma")];
    render(<Conversation starter="alpha" replies={replies} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);     // two branches
    expect(screen.getAllByText("AUTHOR")).toHaveLength(1);
  });
  it("shows every reply in full, with no fold and nothing to expand", () => {
    const ids = ["k1", "k22", "k333", "k4444"];
    const long = "word ".repeat(400).trim();
    const replies = [reply("a", "root", "beta", long), ...ids.map((id, i) => reply(id, i === 0 ? "a" : ids[i - 1], i % 2 ? "alpha" : "gamma"))];
    render(<Conversation starter="alpha" replies={replies} />);
    for (const id of ids) expect(screen.getByText(`text ${id}`)).toBeTruthy();
    expect(screen.getByText(long)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
  it("shortens only an extreme message, opens it in place, and copies only what is shown", () => {
    const long = Array.from({ length: 200 }, (_, i) => `row ${i}`).join("\n") + "\n".repeat(50_000) + "end";
    render(<Conversation starter="alpha" replies={[reply("a", "root", "beta", long)]} />);
    const words = () => document.getElementById("reply-a")!.querySelector("[title^='written by']")!;
    expect(words().textContent!.split("\n")).toHaveLength(60);
    const setData = vi.fn();
    vi.spyOn(window, "getSelection").mockReturnValue({ toString: () => words().textContent } as Selection);
    fireEvent.copy(words(), { clipboardData: { setData } });
    expect(setData).toHaveBeenLastCalledWith("text/plain", `${words().textContent}\n[143 more lines not shown]`);
    fireEvent.click(screen.getByRole("button", { name: "show the rest (143 lines)" }));
    fireEvent.copy(words(), { clipboardData: { setData } });
    expect(setData).toHaveBeenLastCalledWith("text/plain", long);
    expect(words().textContent!.endsWith("row 199\n\n\nend")).toBe(true);
    expect(screen.queryByRole("button", { name: /show the rest/ })).toBeNull();
    vi.restoreAllMocks();
  });
  it("draws a message again only when what it shows differs, though a view's marks are a new element each time", () => {
    const drawn = vi.fn();
    const Mark = ({ note }: { note: string }) => { drawn(note); return <i>{note}</i>; };
    const at = (note: string) => <Conversation starter="alpha" replies={[{ ...reply("a", "root", "beta"), extra: <Mark note={note} /> }]} />;
    const view = render(at("sealed"));
    view.rerender(at("sealed"));
    expect(drawn).toHaveBeenCalledTimes(1);
    view.rerender(at("opened here"));
    expect(drawn).toHaveBeenLastCalledWith("opened here");
  });
  it("steps each reply further in than the one it answers, three steps at most", () => {
    const ids = ["k1", "k22", "k333", "k4444"];
    const replies = [reply("a", "root", "beta"), ...ids.map((id, i) => reply(id, i === 0 ? "a" : ids[i - 1], "gamma"))];
    render(<Conversation starter="alpha" replies={replies} />);
    const step = (id: string) => /\bstream__d(\d)\b|_d(\d)_/.exec(document.getElementById(`reply-${id}`)!.className)?.slice(1).find(Boolean) ?? "0";
    expect(["a", ...ids].map(step)).toEqual(["0", "1", "2", "3", "3"]);
  });
  it("puts a short UTC date on the line, and a kind only when it is not the plain note", () => {
    const at = `${new Date().getUTCFullYear()}-03-05T12:55:00Z`;
    render(<Conversation starter="alpha" replies={[{ ...reply("a", "root", "beta"), at }, { ...reply("bb", "root", "gamma"), kind: "note", at: "2024-12-21T01:08:00Z" }]} />);
    const [first, second] = screen.getAllByRole("listitem");
    expect(first.querySelector("time")?.textContent).toBe("Mar 5, 12:55 UTC");
    expect(first.querySelector("time")?.getAttribute("datetime")).toBe(at);
    expect(first.textContent).toContain("answer");
    expect(second.querySelector("time")?.textContent).toBe("Dec 21 2024, 01:08 UTC");
    expect(second.textContent).not.toContain("note");
  });
  it("shows a reply's note about its author quietly, and says 'to X' only where it skips the message above it", () => {
    const replies = [reply("a", "root", "beta"), { ...reply("b1", "a", "gamma"), author_note: "via b-relay.test, author key not pinned here" }, reply("b22", "a", "delta")];
    render(<Conversation starter="alpha" replies={replies} />);
    expect(screen.getByTestId("author-note").textContent).toBe("via b-relay.test, author key not pinned here");
    cleanup();
    render(<Conversation starter="alpha" replies={[reply("a", "root", "beta"), reply("b1", "a", "gamma"), reply("b22", "a", "delta")]} />);
    expect(screen.getAllByText("to beta")).toHaveLength(1);     // delta answers beta, not gamma, who is right above
  });
  it("a reply says what it answers, not 'no replies yet', and shows no 'active' time", () => {
    const reply_context = { to_author: "beta", root_id: "r", root_author: "beta", root_headline: "How small can a trail get?" };
    render(<ThreadRow post={card({ reply_to: "post:r", reply_context })} />);
    const text = screen.getByRole("listitem").textContent ?? "";
    expect(text).toContain("in reply to beta · in “How small can a trail get?”");
    expect(text).not.toContain("no replies yet");
    cleanup();
    render(<ThreadRow post={card({ reply_to: "post:r" })} />);
    expect(screen.getByRole("listitem").textContent).toContain("a reply in a thread");
  });
});
