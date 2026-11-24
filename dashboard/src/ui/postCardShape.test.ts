import { describe, expect, it } from "vitest";
import { postCardShape } from "./homeCardsModel";

// One shape for every Home post card: author = head, topic = caption, likes = foot. No kind, no kind chip.
describe("postCardShape", () => {
  it("heads a post with its author, captions its topic and counts its likes", () => {
    expect(postCardShape({ who: "bob", topicName: "Ideas", likes: 3 })).toEqual({ head: "bob", caption: "Ideas", foot: "3 likes" });
    expect(postCardShape({ who: "bob", topicName: "Ideas", likes: 1 }).foot).toBe("1 like");
  });
  it("shows no chip of any kind", () => {
    expect(postCardShape({ who: "bob", topicName: "Ideas" })).not.toHaveProperty("chip");
  });
  it("an absent topic is an empty caption, never the author", () => {
    expect(postCardShape({ who: "bob" }).caption).toBe("");
  });
});
