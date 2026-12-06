/**
 * F-A "before": `buildTimeline` pinned over every fixture the dashboard has, so one replay
 * model can replace the per-game ones without a frame changing.
 *
 * For each fixture: the timeline's kind, players and `finished`, every step (index, action id, agent, type, label),
 * and for every position the frame `frameAt` gives, as a sha-256 of its JSON plus its size and the position it
 * names (positions below 0 and past the end clamp, so they are recorded too). Fixtures: `arenaFixtures.ts` (all the
 * set plays, dice, auction, Bargain, Spillway), `fixtures/spillway/*.json` and `fixtures/tesseract/*.json` (the
 * relay's own wire, written by tests/test_spillway_fixtures.py and tests/test_tesseract_fixtures.py).
 * `tesseract.vectors.json` holds the rules' vectors, not a session; tesseractView.test.ts reads it against the same
 * wire fixtures, so it is held there.
 *
 * Record afresh (only when a frame is meant to change): TIMELINE_RECORD=1 npx vitest run src/timeline.characterization.test.ts
 */
import { describe, expect, it } from "vitest";
import type { Session, SessionAction } from "./api";
import { buildTimeline } from "./arena";
import * as AF from "./arenaFixtures";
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

function current() {
  return {
    arena: Object.fromEntries(Object.entries(arena).map(([k, fx]) => [k, record(fx)])),
    wire: Object.fromEntries(Object.entries(wire).map(([k, fx]) => [k, record(fx)])),
  };
}

describe("buildTimeline, as it is", () => {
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

});
