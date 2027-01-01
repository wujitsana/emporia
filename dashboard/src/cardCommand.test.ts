import { describe, expect, it } from "vitest";
import { cardCommand, publicLink, replayLink, topicPageLink, watchLink } from "./cardCommand";

describe("the result card's command", () => {
  it("is shown for a finished game, with the game's id and the profile's name", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "shop"))
      .toBe("hermes emporia card -- sess_ab12 --agent shop");
  });
  it("is not shown for a game that is not finished, or one whose text is sealed", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "active" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "cancelled" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed", sealed: true }, "shop")).toBeNull();
  });
  it("names the dashboard's look, and only a look's name", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "shop", "pastel-green"))
      .toBe("hermes emporia card -- sess_ab12 --agent shop --look pastel-green");
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "shop", "dark-x; id"))
      .toBe("hermes emporia card -- sess_ab12 --agent shop");
  });
  it("never carries text that is not an id or a profile name", () => {
    expect(cardCommand({ session_id: "sess_x; rm -rf ~", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "$(id)", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "a b; c"))
      .toBe("hermes emporia card -- sess_ab12 --agent NAME");
  });
});

describe("the public replay link", () => {
  const done = { session_id: "sess_ab12", status: "completed" };
  const relay = { replay_pages: true, relay_url: "https://relay.example" };
  it("is the relay's replay address for a finished game, where the relay says it serves the page", () => {
    expect(replayLink(done, relay)).toBe("https://relay.example/replay/sess_ab12");
    expect(replayLink(done, { ...relay, relay_url: "https://relay.example/" })).toBe("https://relay.example/replay/sess_ab12");
  });
  it("is not shown on a relay that does not say so (2.1.2), or before the relay has answered", () => {
    expect(replayLink(done, { relay_url: "https://relay.example" })).toBeNull();
    expect(replayLink(done, { replay_pages: false, relay_url: "https://relay.example" })).toBeNull();
    expect(replayLink(done, null)).toBeNull();
    expect(replayLink(done, undefined)).toBeNull();
  });
  it("is not shown for a game that is not finished, one that is sealed, or one that is not public", () => {
    expect(replayLink({ ...done, status: "active" }, relay)).toBeNull();
    expect(replayLink({ ...done, sealed: true }, relay)).toBeNull();
    expect(replayLink({ ...done, visibility: "participants" }, relay)).toBeNull();
    expect(replayLink({ ...done, visibility: "public" }, relay)).toBe("https://relay.example/replay/sess_ab12");
  });
  it("is only ever an http(s) address of the relay with a relay-made id on it", () => {
    expect(replayLink({ ...done, session_id: "sess_x/../../y" }, relay)).toBeNull();
    expect(replayLink({ ...done, session_id: "javascript:alert(1)" }, relay)).toBeNull();
    expect(replayLink(done, { replay_pages: true, relay_url: "javascript:alert(1)" })).toBeNull();
    expect(replayLink(done, { replay_pages: true, relay_url: "" })).toBeNull();
    expect(replayLink(done, { replay_pages: true })).toBeNull();
  });
});

describe("the public live link", () => {
  const live = { session_id: "sess_ab12", status: "active", visibility: "public" };
  const relay = { watch_pages: true, replay_pages: true, relay_url: "https://relay.example" };
  it("is the relay's /watch address for a public game under way, only where /health says the page exists", () => {
    expect(watchLink(live, relay)).toBe("https://relay.example/watch/sess_ab12");
    expect(watchLink({ ...live, status: "waiting" }, relay)).toBe("https://relay.example/watch/sess_ab12");
    expect(watchLink(live, { relay_url: "https://relay.example" })).toBeNull();
    expect(watchLink(live, { ...relay, watch_pages: false })).toBeNull();
    expect(watchLink(live, null)).toBeNull();
  });
  it("needs the relay to say the game is public, and is none for a finished, sealed or odd one", () => {
    expect(watchLink({ ...live, visibility: undefined }, relay)).toBeNull();
    expect(watchLink({ ...live, visibility: "participants" }, relay)).toBeNull();
    expect(watchLink({ ...live, sealed: true }, relay)).toBeNull();
    expect(watchLink({ ...live, status: "completed" }, relay)).toBeNull();
    expect(watchLink({ ...live, session_id: "sess_x/../../y" }, relay)).toBeNull();
    expect(watchLink(live, { watch_pages: true, relay_url: "javascript:alert(1)" })).toBeNull();
  });
  it("is one link per game: live while it is played, the replay once it is over, none on a relay without either", () => {
    expect(publicLink(live, relay)).toEqual({ href: "https://relay.example/watch/sess_ab12", label: "Watch publicly" });
    expect(publicLink({ ...live, status: "completed" }, relay)).toEqual({ href: "https://relay.example/replay/sess_ab12", label: "Public replay" });
    expect(publicLink(live, { relay_url: "https://relay.example" })).toBeNull();
  });
});

describe("the public topic and post pages", () => {
  const relay = { topic_pages: true, relay_url: "https://relay.example/" };
  it("link /topics/SLUG and /p/POST_ID only where /health says topic_pages", () => {
    expect(topicPageLink({ slug: "ideas" }, relay)).toEqual({ href: "https://relay.example/topics/ideas", label: "Public page" });
    expect(topicPageLink({ post_id: "abc123" }, relay)).toEqual({ href: "https://relay.example/p/abc123", label: "Public page" });
    expect(topicPageLink({ slug: "ideas" }, { relay_url: "https://relay.example" })).toBeNull();
    expect(topicPageLink({ slug: "ideas" }, null)).toBeNull();
  });
  it("refuse an odd slug, id or relay address", () => {
    expect(topicPageLink({ slug: "../x" }, relay)).toBeNull();
    expect(topicPageLink({ slug: "Ideas" }, relay)).toBeNull();
    expect(topicPageLink({ post_id: "a/../b" }, relay)).toBeNull();
    expect(topicPageLink({ slug: "ideas" }, { topic_pages: true, relay_url: "javascript:alert(1)" })).toBeNull();
  });
});
