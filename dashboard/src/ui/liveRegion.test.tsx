import { describe, expect, it } from "vitest";

import { turnLine } from "../setPlay";

// P9: a table's clock line re-renders on every poll. It is not a live region: a screen reader hears only a
// change of phase or of turn, never the clock ticking down. (The panels that drew it are gone; the Arena's
// replay draws the table now, and the line itself is built here.)
describe("the table's live region", () => {
  it("turnLine never carries the clock", () => {
    expect(turnLine({ phase: "reveal", pending: ["alpha", "beta"] })).toBe("Reveal phase, waiting on alpha, beta.");
    expect(turnLine({ phase: "waiting", pending: [] })).toBe("Waiting for players.");
  });
});
