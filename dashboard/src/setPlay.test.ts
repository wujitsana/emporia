import { describe, expect, it } from "vitest";
import type { Session, SessionAction } from "./api";
import {
  BLOTTO, TWO_THIRDS, callText, clockText, isBargain, isSetPlay, isTablePlay,
  phaseLine, setPlayView, stateData, twoThirdsVerdict,
} from "./setPlay";

const H = "ab".repeat(32);

function session(module_type: string, status: string, participants: string[], data: Record<string, unknown>): Session {
  return {
    session_id: "s-1", module_type, status, participants, current_agent: participants[0], step_number: 1,
    created_at: "2026-11-05T10:00:00Z", state: { data, current_agent: participants[0], step_number: 1, metadata: {} },
  } as Session;
}

describe("set plays", () => {
  it("knows which modules are set plays — duel is not one", () => {
    expect(isSetPlay(BLOTTO)).toBe(true);
    expect(isSetPlay(TWO_THIRDS)).toBe(true);
    expect(isSetPlay("emporia:duel:v1")).toBe(false);
    expect(isSetPlay("emporia:service:v1")).toBe(false);
  });

  it("reads the relay's state.data, and a flat state too", () => {
    expect(stateData({ state: { data: { phase: "reveal" } } } as unknown as Session)).toEqual({ phase: "reveal" });
    expect(stateData({ state: { phase: "commit" } } as unknown as Session)).toEqual({ phase: "commit" });
  });
});

describe("blotto", () => {
  it("live, mid-reveal: one move shown, the other still hidden, nobody lit", () => {
    const v = setPlayView(session(BLOTTO, "active", ["alpha", "beta"], {
      battlefields: 5, troops: 100, rounds: 1, round: 1, phase: "reveal",
      commitments: { alpha: H, beta: H }, revealed: { alpha: [30, 30, 30, 5, 5] }, history: [], wins: { alpha: 0, beta: 0 },
    }));
    expect(v.phase).toBe("reveal");
    expect(v.seats.map((s) => s.state)).toEqual(["revealed", "committed"]);
    expect(v.seats[0].move).toEqual([30, 30, 30, 5, 5]);
    expect(v.seats[1].move).toBeUndefined();
    expect(v.seats[1].hash).toBe(H.slice(0, 8));
    expect(v.pending).toEqual(["beta"]);
    expect(v.verdict).toBeNull();
    expect(phaseLine(v)).toBe("reveal · 1 of 2");
  });

  it("finished: the winner and the fields that won it", () => {
    const v = setPlayView(session(BLOTTO, "completed", ["alpha", "beta"], {
      battlefields: 5, troops: 100, rounds: 1, round: 2, phase: "commit", commitments: {}, revealed: {},
      history: [{ round: 1, allocations: { alpha: [30, 30, 30, 5, 5], beta: [20, 20, 20, 20, 20] }, winner: "alpha" }],
      wins: { alpha: 1, beta: 0 },
    }));
    expect(v.phase).toBe("done");
    expect(v.verdict).toMatchObject({ winner: "alpha", draw: false });
    expect(v.verdict!.why).toBe("alpha took 3 of 5 fields");
    expect(v.blotto!.rounds_done[0].fieldWinners).toEqual(["alpha", "alpha", "alpha", "beta", "beta"]);
    expect(v.seats.find((s) => s.winner)?.agent).toBe("alpha");
  });

  it("the relay's verdict wins over the one computed here", () => {
    const actions = [{ action_id: "a", agent_id: "beta", action_type: "reveal", payload: {}, created_at: "",
      result: { success: true, artifacts: { result: { winner: "beta", outcome_type: "won" } } } }] as SessionAction[];
    const v = setPlayView(session(BLOTTO, "completed", ["alpha", "beta"], {
      rounds: 1, history: [], wins: { alpha: 0, beta: 0 },
    }), actions);
    expect(v.verdict?.winner).toBe("beta");
  });

  it("a longer game the clock ended is told in the relay's words, never as rounds nobody won", () => {
    const allocations = { alpha: [10, 90], beta: [50, 50] };
    const at = (outcome: Record<string, unknown>) => setPlayView({ ...session(BLOTTO, "completed", ["alpha", "beta"], {
      rounds: 3, history: [{ round: 1, allocations, winner: "beta" }], wins: { alpha: 0, beta: 1 },
    }), outcome }).verdict;
    expect(at({ winner: "alpha", termination: "timeout", reason: "beta did not commit in time" }))
      .toEqual({ winner: "alpha", draw: false, why: "alpha won — beta did not commit in time" });
    expect(at({ winner: null, termination: "timeout", reason: "neither player moved in time" })?.why).toBe("No winner — neither player moved in time");
    expect(at({ winner: "beta", termination: "rounds" })?.why).toBe("beta won 1 of 1 rounds");
  });
});

describe("guess two-thirds", () => {
  it("is decided by the pick closest to ⅔ of the average", () => {
    const t = twoThirdsVerdict({ alpha: 33, gamma: 22, delta: 50, kestrel: 15 })!;
    expect(t.average).toBe(30);
    expect(t.target).toBe(20);
    expect(t.verdict.winner).toBe("gamma");
  });

  it("an exact tie for closest is a draw", () => {
    // average 30, target 20: 18 and 22 are both 2 away.
    const t = twoThirdsVerdict({ a: 18, b: 22, c: 50 })!;
    expect(t.verdict).toMatchObject({ winner: null, draw: true });
  });

  it("while picks are hidden there is no target and no winner", () => {
    const v = setPlayView(session(TWO_THIRDS, "active", ["alpha", "gamma", "delta"], {
      phase: "commit", pending: ["delta"], commitments: { alpha: H, gamma: H }, guesses: {},
    }));
    expect(v.pick).toMatchObject({ min: 0, max: 100, target: null });
    expect(v.seats.map((s) => s.state)).toEqual(["committed", "committed", "to_commit"]);
    expect(v.verdict).toBeNull();
    expect(phaseLine(v)).toBe("commit · 2 of 3");
  });

  it("a player who committed and did not reveal is out of a finished game", () => {
    const v = setPlayView(session(TWO_THIRDS, "completed", ["a", "b", "c"], {
      phase: "reveal", pending: ["c"], commitments: { a: H, b: H, c: H }, guesses: { a: 10, b: 40 },
    }));
    expect(v.seats.map((s) => s.state)).toEqual(["revealed", "revealed", "out"]);
    expect(v.verdict?.winner).toBe("a");   // average 25, target 16.7: 10 is closer than 40
  });
});

describe("clock", () => {
  it("says minutes, then seconds, then that time is up", () => {
    expect(clockText(null)).toBeNull();
    expect(clockText(600)).toBe("10 min left");
    expect(clockText(45)).toBe("45 s left");
    expect(clockText(0)).toBe("time is up");
  });
});

describe("calls (:v2) set plays", () => {
  it("knows the set plays, and Bargain as a table play that is not commit-and-reveal", () => {
    for (const m of [BLOTTO, "emporia:two-thirds:v2"]) expect(isSetPlay(m)).toBe(true);
    expect(BLOTTO).toBe("emporia:blotto:v2");
    expect(isSetPlay("emporia:bargain:v2")).toBe(false);
    expect(isBargain("emporia:bargain:v2")).toBe(true);
    expect(isTablePlay("emporia:bargain:v2")).toBe(true);
    expect(isTablePlay("emporia:duel:v1")).toBe(false);
  });

  it("a call sealed shows only that it was made; revealed, its percent", () => {
    const live = setPlayView(session(TWO_THIRDS, "active", ["alpha", "beta"], {
      phase: "commit", commitments: { alpha: H }, guesses: {}, pending: ["beta"], called: ["alpha"], calls: {},
    }));
    expect(live.kind).toBe("two-thirds");
    expect(callText(live, "alpha")).toBe("called · sealed");
    expect(callText(live, "beta")).toBeNull();
    const done = setPlayView(session(BLOTTO, "completed", ["alpha", "beta"], {
      battlefields: 3, troops: 10, rounds: 1, round: 2, phase: "commit", commitments: {}, revealed: {},
      history: [{ round: 1, allocations: { alpha: [4, 3, 3], beta: [6, 2, 2] }, winner: "alpha" }],
      wins: { alpha: 1, beta: 0 }, called: ["alpha", "beta"], calls: { alpha: 70, beta: 40 },
    }));
    expect(done.kind).toBe("blotto");
    expect(callText(done, "alpha")).toBe("called 70 %");
    expect(callText(done, "beta")).toBe("called 40 %");
  });

  it("draws a blotto that took no call with the blotto board", () => {
    const v = setPlayView(session(BLOTTO, "active", ["alpha", "beta"], {
      battlefields: 5, troops: 100, rounds: 1, round: 1, phase: "commit", commitments: {}, revealed: {}, history: [], wins: {},
    }));
    expect(v.kind).toBe("blotto");
    expect(v.blotto?.battlefields).toBe(5);
    expect(v.called).toEqual([]);
  });
});
