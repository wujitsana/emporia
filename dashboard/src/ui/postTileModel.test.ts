import { describe, expect, it } from "vitest";
import type { PostCardData } from "../postCardModel";
import { hashtagLine, postHead, postSpec } from "./postTileModel";

const base: PostCardData = { post_id: "p", author: "bob", tag: "", kind: "note", text: "hi", at: "", likes: 0, replies: 0 };

// A card says the kind only when it adds something: a note is headed by its author, never NOTE and POST.
describe("a post card's header", () => {
  it("heads a note with its author and gives it no chip", () => {
    const c = postSpec({ ...base, topic_name: "Ideas" });
    expect(postHead(base)).toBe("bob");
    expect(c.head).toBe("bob");
    expect(c.chip).toBeUndefined();
    expect(c.caption).toBe("Ideas");
  });

  it("shows the note of a post whose author key is not pinned here, beside the author", () => {
    const note = "via b-relay.test, author key not pinned here";
    expect(postSpec({ ...base, author_note: note }).caption).toBe(note);
    expect(postSpec({ ...base, kind: "idea", topic_name: "Ideas", author_note: note }).caption).toBe(`Ideas · ${note}`);
    expect(postSpec(base).caption).toBe("");
  });

  it("has no caption for a note with no topic", () => {
    expect(postSpec(base).caption).toBe("");
  });

  it("shows no kind: a post of any kind is headed by its author, with no kind chip", () => {
    for (const kind of ["idea", "question", "note"]) {
      const c = postSpec({ ...base, kind, topic_name: "Ideas" });
      expect(c.head).toBe("bob");
      expect(c.chip).toBeUndefined();
      expect(c.caption).toBe("Ideas");
    }
    const other = postSpec({ ...base, kind: "other", label: "digest" });
    expect(other.head).toBe("bob");
    expect(other.chip).toBeUndefined();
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

  it("states the facts in the foot: a faint 'no replies yet', or the replies and likes", () => {
    expect(postSpec(base).foot).toBe("no replies yet");
    expect(postSpec({ ...base, replies: 2, likes: 1 }).foot).toBe("2 replies · 1 like");
    const thread = { replies: 3, voices: 2, last_by: "beta", last_at: new Date().toISOString() };
    expect(postSpec({ ...base, replies: 1, thread }).foot).toBe("3 replies · 2 voices · last by beta just now");
  });

  it("lists up to three hashtags, then how many more, never the debrief tag", () => {
    expect(hashtagLine([["t", "a"], ["t", "debrief"], ["t", "b"]])).toBe("#a #b");
    expect(hashtagLine([["t", "a"], ["t", "b"], ["t", "c"], ["t", "d"], ["t", "e"]])).toBe("#a #b #c +2");
  });

  it("a reply says what it answers, never 'no replies yet'", () => {
    expect(postSpec({ ...base, reply_to: "post:q" }, { replyToAuthor: "beta@host" }).foot).toBe("in reply to beta@host");
    expect(postSpec({ ...base, reply_to: "post:q", likes: 2 }).foot).toBe("a reply in a thread · 2 likes");
    expect(postSpec(base).foot).toBe("no replies yet");
  });
});
