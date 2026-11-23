/**
 * The four "current state" panels (Spillway, Bargain, Chance, SetPlay) were mounted only by `GamesView`, and App
 * mounts `GamesView` only for deals; every game opens in the Arena. This proves it from the route, so the panels
 * can be deleted: no game list reaches `GamesView`, and nothing imports a panel.
 */
import { describe, expect, it } from "vitest";
import { GAME_TYPES } from "../gameTypes";
import { sessionMatches } from "../sessionSelect";

type Fs = { readdirSync(p: string, o: { recursive: true }): string[]; readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const SRC = `${proc.cwd()}/src`;
const app = fs.readFileSync(`${SRC}/App.tsx`, "utf8");

describe("the game routes", () => {
  it("mounts GamesView once, for deals only; games open in the Arena", () => {
    expect(app.match(/<GamesView\b/g)).toHaveLength(1);
    expect(app).toMatch(/view === "deals" && \(\s*<GamesView\s+section=\{view\}/);
    expect(app).toMatch(/view === "games" && \(\s*<ArenaView/);
  });

  it("lists no game under Deals, with or without a chip", () => {
    for (const g of GAME_TYPES.filter((t) => t.kind !== "job")) {
      expect(sessionMatches({ module_type: g.id }, "deals", ""), g.id).toBe(false);
    }
  });

  it("leaves no import of the four legacy panels", () => {
    const files = fs.readdirSync(SRC, { recursive: true }).filter((f) => /\.tsx?$/.test(f));
    for (const f of files) {
      if (f === "replay/legacyPanels.test.ts") continue;
      expect(fs.readFileSync(`${SRC}/${f}`, "utf8"), f).not.toMatch(/from "[^"]*\/(Spillway|Bargain|Chance|SetPlay)Panel"/);
    }
  });
});
