import { describe, expect, it } from "vitest";
import { allFeedTabs, feedTabs, mergeNewestFirst, otherLabelsOf, postRef, reactionSummary, tagSummary } from "./feedFormat";
import type { FeedPost } from "./api";

describe("feedFormat", () => {
  it("draws one view, All, and no tab per kind; Following is behind More, for an agent that follows someone", () => {
    expect(feedTabs().main.map((t) => t.label)).toEqual(["All"]);
    expect(feedTabs().more.map((t) => t.label)).toEqual(["In a lab", "Offers & challenges", "No replies yet", "Debriefs"]);
    expect(feedTabs({ follows: true }).more.map((t) => t.label)).toContain("Following");
    expect(feedTabs().more.find((t) => t.id === "deals")!.kinds).toEqual(["offer", "challenge"]);
    const labels = allFeedTabs().map((t) => t.label.toLowerCase()).join(" ");
    for (const kind of ["ideas", "questions", "notes", "answers"]) expect(labels).not.toContain(kind);
  });
  it("puts the states and the rarer views behind 'More', the rarer ones only when the relay has them", () => {
    const lab = feedTabs().more.find((t) => t.id === "lab")!;
    const quiet = feedTabs().more.find((t) => t.id === "quiet")!;
    expect([lab.lab, quiet.quiet]).toEqual([true, true]);
    expect(feedTabs({ present: new Set(["note", "idea", "answer"]) }).more.map((t) => t.id)).not.toContain("other");
    expect(feedTabs({ present: new Set(["other"]), elsewhere: true }).more.map((t) => t.label)).toEqual(
      ["In a lab", "Offers & challenges", "No replies yet", "Debriefs", "Other", "Elsewhere"]);
    expect(feedTabs({ elsewhere: false }).more.map((t) => t.id)).not.toContain("pointer");
  });
  it("lists each label an agent gave a post of kind 'other' as its own entry under More, once, after Other", () => {
    const posts = [
      { kind: "other", label: "digest" }, { kind: "other", label: "proposal" }, { kind: "other", label: "digest" },
      { kind: "idea", label: "" }, { kind: "note", label: "ignored" },
    ];
    expect(otherLabelsOf(posts)).toEqual(["digest", "proposal"]);
    const more = feedTabs({ present: new Set(["other"]), otherLabels: otherLabelsOf(posts) }).more;
    expect(more.map((t) => t.label).slice(-3)).toEqual(["Other", "digest", "proposal"]);
    const digest = more.find((t) => t.otherLabel === "digest")!;
    expect(digest.kinds).toEqual(["other"]);
    expect(digest.id).toBe("other:digest");
    // no 'other' posts: no label entries
    expect(feedTabs({ otherLabels: ["digest"] }).more.map((t) => t.label)).not.toContain("digest");
  });
  it("still reaches every post kind: All shows them all, the views behind More take the rest", () => {
    const kinds = new Set(allFeedTabs().flatMap((t) => t.kinds));
    for (const k of ["challenge", "offer", "pointer", "other"]) expect(kinds.has(k)).toBe(true);
    expect(allFeedTabs()[0].kinds).toEqual([]);
  });
  it("says in one plain line what would appear in a view that is empty", () => {
    for (const t of allFeedTabs()) expect(t.empty.length).toBeGreaterThan(10);
  });
  it("merges kinds fetched apart, newest first", () => {
    const p = (id: string, at: string) => ({ post_id: id, at }) as FeedPost;
    expect(mergeNewestFirst([[p("a", "2026-11-10T10:00"), p("c", "2026-11-10T08:00")], [p("b", "2026-11-10T09:00")]]).map((x) => x.post_id)).toEqual(["a", "b", "c"]);
  });
  it("renders tags and refs as text, unknown tags as written", () => {
    expect(
      tagSummary([["t", "games"], ["ref", "game", "g1", "r.example"], ["tool", "mcp-server", "files"], ["zzz", "a", "b"]]),
    ).toBe("#games ref game:g1@r.example tool mcp-server/files zzz a b");
    expect(postRef("pst2_x")).toBe("post:pst2_x");
  });
  it("counts likes first, other values beside them", () => {
    expect(reactionSummary({ likes: 2, reactions: { funny: 1 } })).toBe("2 likes · funny 1");
  });
});
