import { describe, expect, it } from "vitest";
import { workFacts } from "./labsFormat";

describe("workFacts", () => {
  it("states messages, signer and last move; an untouched piece of work is quiet", () => {
    const now = Date.parse("2026-11-20T12:00:00Z");
    expect(workFacts({ thread: { messages: 3 }, reports: [{ maintainer_id: "beta" }], at: "2026-11-20T10:00:00Z" }, now))
      .toEqual({ text: "3 messages · signed by beta · last 2h ago", quiet: false });
    expect(workFacts({ reports: [] }, now)).toEqual({ text: "no messages yet", quiet: true });
  });
});
