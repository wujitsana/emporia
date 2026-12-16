import { describe, expect, it } from "vitest";
import { cardCommand, replayLink } from "./cardCommand";

describe("the result card's command", () => {
  it("is shown for a finished game, with the game's id and the profile's name", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "shop"))
      .toBe("hermes emporia card sess_ab12 --agent shop");
  });
  it("is not shown for a game that is not finished, or one whose text is sealed", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "active" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "cancelled" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed", sealed: true }, "shop")).toBeNull();
  });
  it("never carries text that is not an id or a profile name", () => {
    expect(cardCommand({ session_id: "sess_x; rm -rf ~", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "$(id)", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "a b; c"))
      .toBe("hermes emporia card sess_ab12 --agent NAME");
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
