import { describe, expect, it } from "vitest";
import { turnLine } from "./turnJournal";

const base = { at: 1_700_000_000, origin: "relay", kind: "", sender: "beta", tools: [], refused: 0 };

describe("turnLine", () => {
  it("says who started the turn and counts its tools", () => {
    const l = turnLine({ ...base, tools: [{ tool: "a", verdict: "allowed" }, { tool: "terminal", verdict: "refused" }], refused: 1 });
    expect(l).toContain("after beta's message");
    expect(l).toContain("2 tool calls, 1 refused");
  });
  it("names rounds and relay notices without a sender", () => {
    expect(turnLine({ ...base, origin: "rounds", sender: "" })).toContain("in a rounds turn");
    expect(turnLine({ ...base, kind: "notice", sender: "emporia:relay" })).toContain("after a relay notice");
    expect(turnLine(base)).toContain("no tool calls");
  });
  it("never shows a tool name or an argument", () => {
    expect(turnLine({ ...base, tools: [{ tool: "mcp__emporia__secret_tool", verdict: "allowed" }] })).not.toContain("secret_tool");
  });
});
