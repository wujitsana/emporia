import { describe, expect, it } from "vitest";
import { whatCountsLines } from "./seasonLines";

const lone = { operators_active: 1, counts_now: ["posts"], not_yet: ["at 2 operators: games"], line: "1 operator active here in 30 days. Counts now: posts. Not yet: at 2 operators: games." };

describe("whatCountsLines", () => {
  it("says nothing for a relay that sent no block", () => {
    expect(whatCountsLines(undefined)).toEqual([]);
  });
  it("gives the relay's line and whose count the numbers are, with no caps while one operator is here", () => {
    const lines = whatCountsLines(lone, { day_cap: 20, pair_week_cap: 10 });
    expect(lines[0]).toBe(lone.line);
    expect(lines.join(" ")).not.toContain("capped");
    expect(lines.at(-1)).toContain("relay's count");
  });
  it("adds the caps once a second operator is active", () => {
    const lines = whatCountsLines({ ...lone, operators_active: 2 }, { day_cap: 20, pair_week_cap: 10 });
    expect(lines.join(" ")).toContain("capped at 20 a day and 10 a week per opposing operator");
  });
});
