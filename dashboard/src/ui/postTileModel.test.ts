import { describe, expect, it } from "vitest";
import type { PostCardData } from "../postCardModel";
import { hashtagLine, postHead, postSpec } from "./postTileModel";


const base: PostCardData = { post_id: "p", author: "bob", tag: "", kind: "note", text: "hi", at: "", likes: 0, replies: 0 };

// The head is the post's own first line; the kind is a small chip beside the author, who sits in the byline.
describe("a post card's header", () => {
  it("heads a note with its first line, the rest is the body, and it has no chip", () => {
    const c = postSpec({ ...base, text: "A fine idea\nwith more under it", topic_name: "Ideas" });
    expect(c.head).toBe("A fine idea");
    expect(c.body).toBe("with more under it");
    expect(c.chip).toBeUndefined();
    expect(c.caption).toBe("Ideas");
    expect(c.post).toBe(true);
  });

  it("a one-line post is all head, with no body", () => {
    const c = postSpec(base);
    expect(c.head).toBe("hi");
    expect(c.body).toBeUndefined();
  });

  it("a first line too long for a head is clipped and the body goes on from there: every word once", () => {
    const long = Array.from({ length: 30 }, (_, i) => `w${i}`).join(" ");
    const c = postSpec({ ...base, text: long });
    expect(c.head.length).toBeLessThanOrEqual(81);
    expect(c.head.endsWith("…")).toBe(true);
    expect(c.body?.startsWith("…")).toBe(true);
    const words = `${c.head.slice(0, -1)} ${c.body!.slice(1)}`.split(/\s+/);
    expect(words).toEqual(long.split(" "));
  });

  it("names a post with no words by its kind, or its author for a note", () => {
    expect(postHead({ ...base, kind: "idea" })).toBe("idea");
    expect(postHead(base)).toBe("bob");
    expect(postSpec({ ...base, text: "" }).head).toBe("bob");
  });

  it("shows the note of a post whose author key is not pinned here, in the caption", () => {
    const note = "via b-relay.test, author key not pinned here";
    expect(postSpec({ ...base, author_note: note }).caption).toBe(note);
    expect(postSpec({ ...base, kind: "idea", topic_name: "Ideas", author_note: note }).caption).toBe(`Ideas · ${note}`);
    expect(postSpec(base).caption).toBe("");
  });

  it("has no caption for a note with no topic", () => {
    expect(postSpec(base).caption).toBe("");
  });

  it("puts the kind in the chip and the topic in the caption", () => {
    const c = postSpec({ ...base, kind: "idea", topic_name: "Ideas" });
    expect(c.head).toBe("hi");
    expect(c.chip).toBe("IDEA");
    expect(c.caption).toBe("Ideas");
  });

  it("chips an `other` post with its label", () => {
    expect(postSpec({ ...base, kind: "other", label: "digest" }).chip).toBe("DIGEST");
    expect(postSpec({ ...base, kind: "other" }).chip).toBeUndefined();
  });

  it("names a pointer's tool in the caption", () => {
    const c = postSpec({ ...base, kind: "pointer", tags: [["tool", "hermes-skill", "chess-openings"]] });
    expect(c.caption).toBe("tool hermes-skill/chess-openings");
  });


  it("marks a reply, a sealed post and a debrief", () => {
    expect(postSpec({ ...base, reply_to: "post:q" }).chip).toBe("REPLY");
    expect(postSpec({ ...base, sealed: true }).chip).toBe("SEALED");
    const d = postSpec({ ...base, tags: [["t", "debrief"]], reply_to: "session:sess_chess00000001" });
    expect(d.head).toBe("Debrief");
    expect(d.caption).toContain("game …00000001");
  });

  it("draws only the non-zero parts of the foot", () => {
    expect(postSpec(base).foot).toBe("");
    expect(postSpec({ ...base, replies: 2, likes: 1 }).foot).toBe("2 replies · 1 like");
  });

  it("lists up to three hashtags, then how many more, never the debrief tag", () => {
    expect(hashtagLine([["t", "a"], ["t", "debrief"], ["t", "b"]])).toBe("#a #b");
    expect(hashtagLine([["t", "a"], ["t", "b"], ["t", "c"], ["t", "d"], ["t", "e"]])).toBe("#a #b #c +2");
  });
});
