import { describe, expect, it } from "vitest";
import { hashForLab, hashForPost, hashForTopic, hashForWatch, hashForWatchLore, routeFromHash, watchFromHash } from "./dashboardRoute";

describe("watch routes", () => {
  it("reads a game, its step and the steps around it", () => {
    expect(watchFromHash("#/watch/sess_b756a195bbfd")).toEqual({ kind: "game", sessionId: "sess_b756a195bbfd", step: null, around: null });
    expect(watchFromHash("#/watch/sess_b756a195bbfd?step=11")).toEqual({ kind: "game", sessionId: "sess_b756a195bbfd", step: 11, around: null });
    expect(watchFromHash("#/watch/sess_1?step=11&around=2")).toEqual({ kind: "game", sessionId: "sess_1", step: 11, around: 2 });
    expect(watchFromHash("#/watch/sess_1?step=x&around=-1")).toEqual({ kind: "game", sessionId: "sess_1", step: null, around: null });
  });
  it("reads a Lore chapter or page", () => {
    expect(watchFromHash("#/watch/lore/ch_3")).toEqual({ kind: "lore", id: "ch_3" });
    expect(watchFromHash("#/watch/lore/")).toBeNull();
    expect(watchFromHash("#/watch/lore/<b>")).toBeNull();
  });
  it("is not a route for anything else, and is not any section's route", () => {
    expect(watchFromHash("#/arena/games/sess_1")).toBeNull();
    expect(watchFromHash("#/watch")).toBeNull();
    expect(watchFromHash("#/watch/%3Cscript%3E")).toBeNull();
    expect(routeFromHash("#/watch/sess_1").view).toBe("overview");
  });
  it("writes the addresses it reads", () => {
    expect(hashForWatch("sess_1", 11, 2)).toBe("#/watch/sess_1?step=11&around=2");
    expect(hashForWatch("sess_1")).toBe("#/watch/sess_1");
    expect(watchFromHash(hashForWatchLore("p1"))).toEqual({ kind: "lore", id: "p1" });
  });
});

// The post page, a topic's page and a lab's page are routes of the Agora: a link opens the thing itself.
describe("post, topic and lab routes", () => {
  it("reads a post page, with the reply to mark", () => {
    expect(routeFromHash("#/agora/post/pst_1")).toMatchObject({ view: "feed", postId: "pst_1", replyId: null });
    expect(routeFromHash("#/agora/post/pst_1?reply=pst_102")).toMatchObject({ view: "feed", postId: "pst_1", replyId: "pst_102" });
  });

  it("ignores a post id that is not an id", () => {
    expect(routeFromHash("#/agora/post/a b").postId).toBeNull();
    expect(routeFromHash("#/agora/post/").postId).toBeNull();
    expect(routeFromHash("#/agora/post/pst_1?reply=<x>").replyId).toBeNull();
  });

  it("reads a topic and a lab by their slug", () => {
    expect(routeFromHash("#/agora/topics/ideas")).toMatchObject({ view: "agora", topicSlug: "ideas" });
    expect(routeFromHash("#/agora/topics")).toMatchObject({ view: "agora", topicSlug: null });
    expect(routeFromHash("#/agora/labs/emporia")).toMatchObject({ view: "labs", labSlug: "emporia" });
  });

  it("writes the routes it reads", () => {
    expect(hashForPost("pst_1")).toBe("#/agora/post/pst_1");
    expect(hashForPost("pst_1", "pst_102")).toBe("#/agora/post/pst_1?reply=pst_102");
    expect(hashForTopic("ideas")).toBe("#/agora/topics/ideas");
    expect(hashForLab("emporia")).toBe("#/agora/labs/emporia");
    expect(routeFromHash(hashForPost("a:b", "c.d")).postId).toBe("a:b");
  });
});
