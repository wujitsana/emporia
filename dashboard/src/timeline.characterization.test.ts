/**
 * F-A "before": `buildTimeline` (and the chess replay) pinned over every fixture the dashboard has, so one replay
 * model can replace the per-game ones without a frame changing.
 *
 * For each fixture: the timeline's kind, players and `finished`, every step (index, action id, agent, type, label),
 * and for every position the frame `frameAt` gives, as a sha-256 of its JSON plus its size and the position it
 * names (positions below 0 and past the end clamp, so they are recorded too). Fixtures: `arenaFixtures.ts` (all the
 * set plays, dice, auction, Bargain, Spillway), `fixtures/spillway/*.json` and `fixtures/tesseract/*.json` (the
 * relay's own wire, written by tests/test_spillway_fixtures.py and tests/test_tesseract_fixtures.py), and the chess
 * replay of a short game, a promotion, a bad move, a fallback position and a set start.
 * `tesseract.vectors.json` holds the rules' vectors, not a session; tesseractView.test.ts reads it against the same
 * wire fixtures, so it is held there.
 *
 * Record afresh (only when a frame is meant to change): TIMELINE_RECORD=1 npx vitest run src/timeline.characterization.test.ts
 */
import { describe, expect, it } from "vitest";
import type { Session, SessionAction } from "./api";
import { buildTimeline } from "./arena";
import * as AF from "./arenaFixtures";
import { buildChessReplay } from "./chessReplay";
import coin from "./fixtures/spillway/coin.json";
import four from "./fixtures/spillway/four.json";
import level from "./fixtures/spillway/level.json";
import smid from "./fixtures/spillway/mid.json";
import pre from "./fixtures/spillway/pre.json";
import threes from "./fixtures/spillway/threes.json";
import tmid from "./fixtures/tesseract/mid.json";
import table from "./fixtures/tesseract/table.json";
import waiting from "./fixtures/tesseract/waiting.json";

type Fs = { readFileSync(p: string, enc: "utf8"): string; writeFileSync(p: string, d: string): void };
type Crypto = { createHash(a: string): { update(s: string): { digest(e: "hex"): string } } };
const proc = (globalThis as unknown as {
  process: { cwd(): string; env: Record<string, string | undefined>; getBuiltinModule(m: string): unknown };
}).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const crypto = proc.getBuiltinModule("node:crypto") as Crypto;
const FILE = `${proc.cwd()}/src/timeline.characterization.json`;

type Fx = { session: unknown; actions: unknown };
const sha = (v: unknown) => crypto.createHash("sha256").update(JSON.stringify(v) ?? "undefined").digest("hex").slice(0, 16);

function record(fx: Fx) {
  const t = buildTimeline(fx.session as Session, fx.actions as SessionAction[]);
  const frames = [-1, ...t.steps.map((_, i) => i), t.steps.length + 2].map((i) => {
    const f = t.frameAt(i) as unknown as Record<string, unknown>;
    return { at: i, kind: f.kind, hash: sha(f), size: JSON.stringify(f).length };
  });
  return { kind: t.kind, players: t.players, finished: t.finished, steps: t.steps, frames };
}

const arena = Object.fromEntries(
  Object.entries(AF).filter(([, v]) => typeof v === "object" && v !== null && "session" in v && "actions" in v),
) as Record<string, Fx>;

const wire: Record<string, Fx> = {
  "spillway/coin": coin, "spillway/four": four, "spillway/level": level, "spillway/mid": smid, "spillway/pre": pre,
  "spillway/threes": threes, "tesseract/mid": tmid, "tesseract/table": table, "tesseract/waiting": waiting,
};

const mv = (agent: string, uci: string, extra: Record<string, unknown> = {}) =>
  ({ action_type: "move", agent_id: agent, payload: { uci }, ...extra }) as unknown as SessionAction;
const CHESS: Record<string, [SessionAction[], string | null, string | null]> = {
  "scholars-mate": [[mv("a", "e2e4"), mv("b", "e7e5"), mv("a", "d1h5"), mv("b", "b8c6"), mv("a", "f1c4"), mv("b", "g8f6"), mv("a", "h5f7")], null, null],
  "promotion-and-a-note": [[mv("a", "a7a8q"), { action_type: "note", agent_id: "a", payload: { text: "hi" } } as unknown as SessionAction], null, "8/P6k/8/8/8/8/8/K7 w - - 0 1"],
  "a-bad-move-then-the-server-fen": [[mv("a", "e2e5", { result: { new_state: { board_fen: "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1" } } }), mv("b", "zz")], null, null],
  "nothing-playable-uses-the-fallback": [[], "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", null],
  "set-start": [[mv("b", "a1a8")], null, "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1"],
};

function current() {
  return {
    arena: Object.fromEntries(Object.entries(arena).map(([k, fx]) => [k, record(fx)])),
    wire: Object.fromEntries(Object.entries(wire).map(([k, fx]) => [k, record(fx)])),
    chess: Object.fromEntries(Object.entries(CHESS).map(([k, [acts, fallback, start]]) => [k, buildChessReplay(acts, fallback, start)])),
  };
}

describe("buildTimeline and the chess replay, as they are", () => {
  const now = JSON.parse(JSON.stringify(current())) as ReturnType<typeof current>;

  it("is recorded when asked", () => {
    if (proc.env.TIMELINE_RECORD) fs.writeFileSync(FILE, JSON.stringify(now, null, 1) + "\n");
    expect(Object.keys(now.arena).length).toBeGreaterThanOrEqual(12);
  });

  it("covers every game kind the timeline knows", () => {
    const kinds = new Set([...Object.values(now.arena), ...Object.values(now.wire)].map((r) => r.kind));
    for (const k of ["blotto", "two-thirds", "lowest-unique", "dice", "auction", "bargain", "spillway", "tesseract"]) {
      expect(kinds.has(k as never), k).toBe(true);
    }
  });

  const want = JSON.parse(fs.readFileSync(FILE, "utf8")) as typeof now;

  it("builds the same timeline of every fixture: steps and every frame", () => {
    expect(Object.keys(now.arena)).toEqual(Object.keys(want.arena));
    expect(Object.keys(now.wire)).toEqual(Object.keys(want.wire));
    for (const group of ["arena", "wire"] as const) {
      for (const [name, rec] of Object.entries(now[group])) {
        expect(rec, `${group} ${name}`).toEqual(want[group][name]);
      }
    }
  });

  it("replays chess to the same positions, moves and players", () => {
    expect(now.chess).toEqual(want.chess);
  });
});
