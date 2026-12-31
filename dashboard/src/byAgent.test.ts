import { describe, expect, it } from "vitest";
import type { Session, SessionAction } from "./api";
import { buildTimeline, playerName } from "./arena";
import * as fixtures from "./arenaFixtures";
import { byAgent } from "./byAgent";

type Game = { session: Session; actions: SessionAction[] };
const isGame = (v: unknown): v is Game => !!v && typeof v === "object" && "session" in v && "actions" in v;
const games = Object.entries(fixtures).filter((e): e is [string, Game] => isGame(e[1]));
const frames = (g: Game) => {
  const t = buildTimeline(g.session, g.actions);
  return JSON.stringify(t.steps.map((_, i) => t.frameAt(i)));
};

describe("byAgent", () => {
  it("answers only for what was put in it", () => {
    expect(byAgent()["constructor"]).toBeUndefined();
    expect(byAgent({ constructor: 3 })["constructor"]).toBe(3);
    expect(byAgent<number>([1])["0"]).toBeUndefined();
  });

  it("every game replays the same for a player whose name every plain object answers to", () => {
    expect(games.length).toBeGreaterThan(4);
    for (const [name, g] of games) {
      const renamed = (s: string) => s.replaceAll("beta", "constructor")   // still second in the alphabet: a tie lists names in order;
      expect(frames(JSON.parse(renamed(JSON.stringify(g)))), name).toBe(renamed(frames(g)));
    }
  });

  it("such a name is shown as itself when the address book does not hold it", () => {
    expect(playerName("constructor", {})).toBe("constructor");
  });
});
