import { describe, expect, it } from "vitest";
import { sealedTopicPosts, withOpened } from "./sealedTopic";
import type { PostCardData } from "./postCardModel";

const ENV = JSON.stringify({ v: 1, alg: "x25519-hkdf-aesgcm", epk: "00", n: "AA", ct: "AA", keys: { a: {} } });

describe("sealed topic posts opened locally", () => {
  it("asks the console only for sealed posts that carry an envelope", () => {
    const posts = [
      { post_id: "a", kind: "sealed", text: ENV, author_id: "x" },
      { post_id: "b", kind: "sealed", text: "plain", author_id: "x" },
      { post_id: "c", kind: "note", text: ENV, author_id: "x" },
    ];
    expect(sealedTopicPosts(posts).map((p) => p.post_id)).toEqual(["a"]);
  });

  it("puts the opened text where the chip was", () => {
    const card = { post_id: "a", kind: "sealed", text: "", sealed: true } as PostCardData;
    const shown = withOpened(card, { kind: "note", label: "", text: "hello", tags: [], quote_of: null });
    expect(shown.text).toBe("hello");
    expect(shown.openedHere).toBe(true);
    expect(withOpened(card, undefined)).toBe(card);
  });
});
