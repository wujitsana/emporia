import { describe, expect, it } from "vitest";
import type { Session, SessionAction } from "./api";
import { buildTimeline } from "./arena";
import { act, session } from "./arenaFixtures";
import { bargainView } from "./bargain";
import { chanceView } from "./chance";
import { gameResult } from "./gameResult";
import { measureFrameAt } from "./measure";
import { setPlayView } from "./setPlay";
import { spillwayView } from "./spillway";
import { tesseractResult } from "./tesseract";

/** A game a clock ended: completed, its `outcome` on the session, and no action that carries a result. */
const ended = (module: string, outcome: Record<string, unknown>, data: Record<string, unknown> = {}): Session =>
  ({ ...session(module, data), status: "completed", outcome });

const H = "ab".repeat(32);
const FORFEIT = { winner: null, termination: "forfeit", reason: "beta did not reveal its bid in time", out: ["beta"], bids: { alpha: 140 } };
const TIMEOUT = { winner: null, termination: "timeout", reason: "beta did not commit in time: no auction", bids: {} };
const TABLE = { winner: "alpha", termination: "table", points: { alpha: 12, beta: 5 }, order: ["alpha", "beta"], targets: {} };
const sealed: SessionAction[] = [act("alpha", "commit", { commitment: H })];
const opened: SessionAction[] = [...sealed, act("beta", "commit", { commitment: H }), act("alpha", "reveal", { move: 140 })];

describe("gameResult", () => {
  it("takes the ending action's result before the session's outcome", () => {
    const acts = [act("alpha", "liar", {}, { result: { winner: "beta" } })];
    expect(gameResult(ended("x", TABLE), acts)).toEqual({ winner: "beta" });
    expect(gameResult(ended("x", TABLE), sealed)).toEqual(TABLE);
  });

  it("is nothing for a session that is not completed, or an older relay without an outcome", () => {
    expect(gameResult({ status: "active", outcome: TABLE }, sealed)).toBeNull();
    expect(gameResult({ status: "abandoned", outcome: TABLE }, sealed)).toBeNull();
    expect(gameResult({ status: "completed" }, sealed)).toBeNull();
    expect(gameResult({ status: "completed", outcome: {} }, sealed)).toBeNull();
  });

  it("is what every reader takes", () => {
    expect(chanceView(ended("emporia:cv-auction:v1", TIMEOUT))?.result).toEqual(TIMEOUT);
    expect(chanceView(ended("emporia:liars-dice:v1", TABLE))?.result).toEqual(TABLE);
    const shown = { history: [{ moves: { alpha: { clue: "a" }, beta: { clue: "b" } } }] };
    expect(measureFrameAt(ended("emporia:measure:v1", { reason: "beta ran out of time" }, shown), sealed, sealed.length, true)?.end).toBe("beta ran out of time");
    expect(bargainView(ended("emporia:bargain:v1", TABLE)).result).toEqual(TABLE);
    expect(spillwayView(ended("emporia:spillway:v1", TABLE))?.result?.winner).toBe("alpha");
    expect(tesseractResult(sealed, ended("emporia:tesseract:v1", TABLE))?.winner).toBe("alpha");
    expect(setPlayView(ended("emporia:blotto:v1", { winner: "beta" })).verdict?.winner).toBe("beta");
    expect(setPlayView(ended("emporia:two-thirds:v1", { winner: "beta" }, { guesses: { alpha: 10, beta: 90 } })).verdict?.winner).toBe("beta");
  });
});

describe("a game the clock ended, in the replay", () => {
  const games: [string, Record<string, unknown>, SessionAction[]][] = [
    ["emporia:cv-auction:v1", FORFEIT, opened],
    ["emporia:cv-auction:v1", TIMEOUT, sealed],
    ["emporia:tesseract:v1", TABLE, sealed],
  ];

  it("has the result at the last step and at no step before it", () => {
    for (const [module, outcome, actions] of games) {
      const t = buildTimeline(ended(module, outcome), actions);
      for (let i = 0; i <= actions.length; i++) {
        const frame = t.frameAt(i) as { result?: unknown };
        if (i < actions.length) expect(frame.result, `${module} step ${i}`).toBeNull();
        else expect(frame.result, module).toBeTruthy();
      }
    }
  });
});
