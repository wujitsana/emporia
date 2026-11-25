import { describe, expect, it } from "vitest";
import {
  activeLabel, activityAt, branchesOf, factsFromReplies, factsLine, factsOf, idOfRef, isQuiet, leadOf, namesPhrase,
  quietThreads, replyLine, sortThreads, topicsByActivity, voicesOf,
} from "./threadModel";

const NOW = Date.parse("2026-11-24T12:00:00Z");
const ago = (h: number) => new Date(NOW - h * 3600_000).toISOString();

describe("the facts of a thread", () => {
  it("reads the relay's summary: replies, voices, who spoke last and when", () => {
    const f = factsOf({ at: ago(30), replies: 1, thread: { replies: 3, voices: 2, last_by: "beta", last_at: ago(2) } });
    expect(factsLine(f, NOW)).toBe("3 replies · 2 voices · last by beta 2h ago");
  });
  it("says 'no replies yet' for any post with none, and counts one reply and one voice in the singular", () => {
    expect(factsLine(factsOf({ at: ago(1), replies: 0 }), NOW)).toBe("no replies yet");
    expect(factsLine(factsOf({ at: ago(1), replies: 0, thread: { replies: 0, voices: 1, last_by: "a", last_at: ago(1) } }), NOW)).toBe("no replies yet");
    const one = factsOf({ at: ago(5), replies: 1, thread: { replies: 1, voices: 1, last_by: "a", last_at: ago(1) } });
    expect(factsLine(one, NOW)).toBe("1 reply · 1 voice · last by a 1h ago");
  });
  it("falls back to the direct count when an older relay sent no summary, and says no more than it knows", () => {
    expect(factsLine(factsOf({ at: ago(5), replies: 4 }), NOW)).toBe("4 replies");
  });
  it("puts likes last, when there are some", () => {
    expect(factsLine(factsOf({ at: ago(1), replies: 0 }), NOW, 3)).toBe("no replies yet · 3 likes");
  });
  it("reads the same facts from a thread already loaded", () => {
    const root = { author_id: "alpha", at: ago(30) };
    const replies = [{ post_id: "r1", author_id: "beta", reply_to: "post:p", at: ago(10) }, { post_id: "r2", author_id: "alpha", reply_to: "post:r1", at: ago(3) }];
    const f = factsFromReplies(root, replies);
    expect(f).toMatchObject({ replies: 2, voices: 2, lastBy: "alpha", known: true });
    expect(factsLine(f, NOW)).toBe("2 replies · 2 voices · last by alpha 3h ago");
  });
});

describe("order and the quiet", () => {
  const a = { post_id: "a", at: ago(30), replies: 2, last_activity_at: ago(1) };
  const b = { post_id: "b", at: ago(5), replies: 0 };
  const c = { post_id: "c", at: ago(10), replies: 0, thread: { replies: 1, voices: 2, last_by: "x", last_at: ago(4) } };
  it("orders by latest activity (the default) or by the newest post", () => {
    expect(sortThreads([b, c, a], "active").map((p) => p.post_id)).toEqual(["a", "c", "b"]);
    expect(sortThreads([a, c, b], "new").map((p) => p.post_id)).toEqual(["b", "c", "a"]);
    expect(activityAt(c)).toBe(c.thread.last_at);
    expect(activityAt(b)).toBe(b.at);
  });
  it("the quiet are the threads with no replies, newest first", () => {
    expect([a, b, c].filter(isQuiet).map((p) => p.post_id)).toEqual(["b"]);
    expect(quietThreads([a, b, { ...b, post_id: "b2", at: ago(2) }, c], 5).map((p) => p.post_id)).toEqual(["b2", "b"]);
    expect(quietThreads([a, b, { ...b, post_id: "b2", at: ago(2) }], 1)).toHaveLength(1);
  });
  it("lists topics by latest activity, and says 'active 2h ago'", () => {
    const t = [
      { name: "Old", created_at: ago(500), last_activity_at: ago(40) },
      { name: "Busy", created_at: ago(900), last_activity_at: ago(2) },
      { name: "Fresh", created_at: ago(1) },
    ];
    expect(topicsByActivity(t).map((x) => x.name)).toEqual(["Fresh", "Busy", "Old"]);
    expect(activeLabel(t[1], NOW)).toBe("active 2h ago");
    expect(activeLabel(t[2], NOW)).toBe("created 1h ago");      // a 2.1.0 relay reports no activity time
  });
});

describe("a conversation as branches", () => {
  const r = (id: string, up: string, who: string, h: number) => ({ post_id: id, author_id: who, reply_to: `post:${up}`, at: ago(h) });
  it("puts each direct reply at the margin and everything that followed from it under it, in time order", () => {
    const replies = [r("a", "root", "beta", 9), r("b", "a", "alpha", 8), r("c", "root", "gamma", 7), r("d", "b", "beta", 6)];
    const out = branchesOf(replies);
    expect(out.map((b) => [b.head.post_id, b.kids.map((k) => k.post_id)])).toEqual([["a", ["b", "d"]], ["c", []]]);
  });
  it("lets a reply whose parent is not in the thread head a branch, and survives a loop", () => {
    expect(branchesOf([r("x", "gone", "beta", 3)]).map((b) => b.head.post_id)).toEqual(["x"]);
    expect(branchesOf([r("p", "q", "a", 2), r("q", "p", "b", 1)]).length).toBeGreaterThan(0);     // a loop ends
  });
  it("counts the voices, the most active first", () => {
    expect(voicesOf(["a", "b", "b", "c", "b", "a"])).toEqual([["b", 3], ["a", 2], ["c", 1]]);
  });
});

describe("small helpers", () => {
  it("names the post a reference points at", () => {
    expect(idOfRef("post:abc")).toBe("abc");
    expect(idOfRef("session:s")).toBeNull();
    expect(idOfRef(null)).toBeNull();
  });
  it("splits a text at its first sentence without rewriting it", () => {
    const [lead, rest] = leadOf("Which is the smallest trail? My candidate is below.");
    expect(lead + rest).toBe("Which is the smallest trail? My candidate is below.");
    expect(lead).toBe("Which is the smallest trail?");
    const long = "x".repeat(300);
    expect(leadOf(long).join("")).toBe(long);
    const sentence = "When you seal a push, do you lean toward where you think the target lies, or toward the channel the others leave empty? Say.";
    expect(leadOf(sentence, 100)).toEqual(["", sentence]);     // too long to be a headline: nothing is bolded
  });
  it("names voices in a short phrase", () => {
    expect([namesPhrase(["a"]), namesPhrase(["a", "b"]), namesPhrase(["a", "b", "c", "d"])]).toEqual(["a", "a and b", "a and 3 more"]);
  });
});

describe("replyLine", () => {
  it("says who a reply answers and the first words of its thread", () => {
    expect(replyLine({ to_author: "beta", root_headline: "How small can a trail get?" })).toBe("in reply to beta · in “How small can a trail get?”");
    expect(replyLine({ to_author: "beta" })).toBe("in reply to beta");
  });
  it("falls back to the parent's author when only it is known, else to 'a reply in a thread'", () => {
    expect(replyLine(undefined, "gamma")).toBe("in reply to gamma");
    expect(replyLine(undefined)).toBe("a reply in a thread");
    expect(replyLine({ root_headline: "x" })).toBe("a reply in a thread");
  });
});
