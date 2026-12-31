// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { SessionAction } from "../../api";
import { buildTimeline } from "../../arena";
import { act, session } from "../../arenaFixtures";
import { ArenaFrame } from "../ArenaFrames";

afterEach(cleanup);

const H = "ab".repeat(32);
const LONG = `${"x".repeat(80)} <img src=x onerror=alert(1)>`;
type Move = Record<string, unknown>;
const TURNS: [Move, Move][] = [
  [{ clue: "a ticking clock" }, { clue: LONG }],
  [{ guess: 62, why: "a hall clock is calm", clue: "a lighthouse in fog" }, { guess: 71, why: "bread is comforting", clue: "a night market" }],
  [{ guess: 34, why: "fog hides it", clue: "one candle" }, { guess: 88, why: "markets are loud", clue: "an empty platform" }],
  [{ guess: 23, why: "a candle is faint" }, { guess: 16, why: "empty is low" }],
];
const actions: SessionAction[] = TURNS.flatMap(([a, b], t) => [
  act("alpha", "commit", { commitment: H }), act("beta", "commit", { commitment: H }),
  act("alpha", "reveal", { move: a }), act("beta", "reveal", { move: b }, t === 3 ? { result: { winner: null, reason: "both showed round three" } } : undefined),
]);
/** What `state.data.rounds` holds where the relay serves it. */
const ROUNDS = [[67, 29], [83, 19], [27, 45]].map(([a, b], k) => ({
  scale: ["quiet", "loud"], place: "the harbor",
  // as `picture()` has it: numbers by their owner, gaps by the guesser, each against the other's number
  numbers: { alpha: a, beta: b },
  gaps: { beta: Math.abs((TURNS[k + 1][1].guess as number) - a), alpha: Math.abs((TURNS[k + 1][0].guess as number) - b) },
}));

const at = (step: number, data: Record<string, unknown> = { rounds: ROUNDS }, acts = actions) => {
  const t = buildTimeline(session("emporia:measure:v1", data), acts);
  return render(<ArenaFrame frame={t.frameAt(step)} book={undefined} />).container;
};

describe("MeasureBoard", () => {
  it("shows each clue, the number, the guess, the gap and why at the end of a finished game", () => {
    const c = at(actions.length);
    expect(c.querySelector('p[role="status"]')?.textContent).toMatch(/^Off by \d+\.\d on average$/);
    for (const words of ["a ticking clock", "number 67", "beta guessed 71", "off by 4", "off by 33", "bread is comforting", "quiet", "loud", "the harbor", "6 guesses · 0 is a perfect read"]) {
      expect(c.textContent).toContain(words);
    }
    expect(c.querySelectorAll("table tbody tr").length).toBe(6);
  });

  it("prints the difference of the two numbers it shows, whatever gap it is served", () => {
    const wrong = ROUNDS.map((r) => ({ ...r, gaps: { alpha: 99, beta: 99 } }));
    const c = at(actions.length, { rounds: wrong });
    const facts = [...c.querySelectorAll("p")].map((p) => p.textContent ?? "").filter((t) => t.includes("off by"));
    expect(facts.length).toBe(6);
    for (const line of facts) {
      const [, number, guess, off] = /number (\d+).*guessed (\d+).*off by (\d+)/.exec(line)!;
      expect(Number(off), line).toBe(Math.abs(Number(number) - Number(guess)));
    }
  });

  it("draws what was opened when the session carries no rounds: no number, gap or end word is made up", () => {
    const c = at(actions.length, {});
    expect(c.textContent).toContain("a ticking clock");
    expect(c.textContent).toContain("beta guessed 71");
    expect(c.textContent).not.toMatch(/number \d|off by \d|on average|quiet/);
  });

  it("holds nothing of a sealed move, in words, marks or the table", () => {
    // turn 2: both sealed, neither opened; the relay's numbers and gaps are already in the data handed over
    const c = at(6);
    expect(c.textContent).toContain("a ticking clock");
    expect(c.textContent).toContain("sealed");
    const html = c.innerHTML;
    for (const hidden of ["lighthouse", "night market", "calm", "comforting", ">62<", ">71<", ">67<", ">29<", "off by <"]) {
      expect(html).not.toContain(hidden);
    }
    expect(c.querySelectorAll('[class*="number"], [class*="guess"], [class*="gap"]').length).toBe(0);
  });

  it("shows a number only once its owner opens the next turn", () => {
    const c = at(7); // alpha opened turn 2, beta has not
    expect(c.textContent).toContain("number 67");
    expect(c.textContent).not.toContain("number 29");
    expect(c.textContent).not.toMatch(/off by \d/);
  });

  it("falls back to the move list for another shape of data", () => {
    for (const draw of [
      () => at(actions.length, { rounds: [{ scale: "quiet" }] }),
      () => at(3, {}, [act("alpha", "commit", { commitment: H }), act("beta", "commit", { commitment: H }), act("alpha", "reveal", { move: 7 })]),
      () => at(1, {}, [act("alpha", "drop", { channel: 1 })]),
    ]) {
      expect(draw().querySelector("[data-kind=log]")).not.toBeNull();
      cleanup();
    }
  });

  it("sets a long clue as plain text", () => {
    const c = at(actions.length);
    expect(c.querySelector("img")).toBeNull();
    expect(c.textContent).toContain(LONG);
  });
});

describe("MeasureBoard in play", () => {
  const shown = (step: number) => [...at(step).querySelectorAll('[aria-hidden] > div')]
    .filter((d) => !d.hasAttribute("data-past")).map((d) => d.querySelector("p")?.textContent?.slice(0, 7));

  it("keeps the round whose guesses just opened in view, with the next one's clues", () => {
    expect(shown(7)).toEqual(["round 1", "round 2"]);
    cleanup();
    expect(shown(actions.length)).toEqual(["round 3"]);
  });
});
