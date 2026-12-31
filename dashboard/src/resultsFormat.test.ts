import { describe, expect, it } from "vitest";
import { verdict } from "./resultsFormat";

describe("how a finished game is told in the results", () => {
  it("a game that names no winner is no draw", () => {
    expect(verdict({ winner: null, outcome_type: "draw", termination: "completed", unscored: true })).toBe("no winner");
    expect(verdict({ winner: null, outcome_type: "draw", termination: "rounds" })).toBe("draw");
  });
});
