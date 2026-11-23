/**
 * R9, one replay path: no component other than `replay/useReplay.ts` owns a playback timer for a game. Any file
 * in `ui/` or `views/` that imports from `replay/` must hold no `setInterval` (the live-match poll and the
 * clocks live in files that do not draw a replay).
 */
import { describe, expect, it } from "vitest";

type Fs = { readdirSync(p: string): string[]; readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const SRC = `${proc.cwd()}/src`;

function sources(dir: string): { file: string; text: string }[] {
  return fs.readdirSync(`${SRC}/${dir}`)
    .filter((f) => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f))
    .map((f) => ({ file: `${dir}/${f}`, text: fs.readFileSync(`${SRC}/${dir}/${f}`, "utf8") }));
}

const IMPORTS_REPLAY = /from\s+"(\.\.\/)+replay\//;
const replayUsers = [...sources("ui"), ...sources("views")].filter((s) => IMPORTS_REPLAY.test(s.text));

describe("one replay path (R9)", () => {
  it("finds the files that draw a replay", () => {
    expect(replayUsers.map((s) => s.file)).toEqual(expect.arrayContaining(["ui/ArenaMatch.tsx", "ui/ArenaFrames.tsx"]));
  });

  it("has no playback timer in them", () => {
    for (const s of replayUsers) expect(s.text, s.file).not.toMatch(/\bsetInterval\s*\(/);
  });

  it("has the one interval in useReplay", () => {
    const hook = fs.readFileSync(`${SRC}/replay/useReplay.ts`, "utf8");
    expect(hook.match(/\bsetInterval\s*\(/g)).toHaveLength(1);
  });
});
