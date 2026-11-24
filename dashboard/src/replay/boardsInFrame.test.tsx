// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Session, SessionAction } from "../api";
import { buildTimeline } from "../arena";
import { act, AUCTION, BARGAIN, BLOTTO, DICE, LOWEST_UNIQUE, session, TWO_THIRDS } from "../arenaFixtures";
import { ArenaFrame } from "../ui/ArenaFrames";
import table from "../fixtures/tesseract/table.json";
import { chessTimeline } from "./chessTimeline";
import { ReplayFrame } from "./ReplayFrame";
import type { Timeline } from "./timeline";
import type { Replay } from "./useReplay";

afterEach(cleanup);

type Fx = { session: unknown; actions: unknown };
const tl = (fx: Fx) => buildTimeline(fx.session as Session, fx.actions as SessionAction[]);

const FOOLS = [act("alpha", "move", { uci: "f2f3" }), act("beta", "move", { uci: "e7e5" }), act("alpha", "move", { uci: "g2g4" }),
  act("beta", "move", { uci: "d8h4" }, { result: { winner: "beta", outcome_type: "won", termination: "Termination.CHECKMATE" } })];
const chess = (): Timeline => chessTimeline({ ...session("emporia:chess:v1", {}), state: {} } as Session, FOOLS);

const GAMES: [string, () => Timeline, RegExp][] = [
  ["blotto", () => tl(BLOTTO), /Winner|alpha|beta/i],
  ["two-thirds", () => tl(TWO_THIRDS), /Winner|alpha|beta/i],
  ["lowest-unique", () => tl(LOWEST_UNIQUE), /Winner|alpha|beta/i],
  ["dice", () => tl(DICE), /Winner: alpha/],
  ["auction", () => tl(AUCTION), /No winner|Winner/],
  ["bargain", () => tl(BARGAIN), /Deal|Winner/],
  ["tesseract", () => tl(table), /won with|tied|draw/],
  ["chess", chess, /Winner: beta \(?|Winner: beta/],
];

function frame(t: Timeline, at: number) {
  const go = vi.fn();
  const replay: Replay = { at, last: t.steps.length - 1, pinned: true, playing: false, speed: 1, setSpeed: vi.fn(), go, toggle: vi.fn(), latest: vi.fn() };
  const utils = render(
    <ReplayFrame replay={replay} steps={t.steps} moments={t.moments} said={new Map()} opened={{}} book={undefined} status="step"
      board={<ArenaFrame frame={t.frameAt(at)} book={undefined} part="main" />}
      boardFoot={<ArenaFrame frame={t.frameAt(at)} book={undefined} part="foot" />} />,
  );
  return { go, ...utils };
}

const after = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

describe.each(GAMES)("%s in the replay frame", (kind, build, band) => {
  it("shows no result band while it runs, and the relay's result as the band at the last step", () => {
    const t = build();
    const mid = frame(t, 1);
    expect(mid.container.querySelector('p[role="status"]')).toBeNull();
    cleanup();
    const end = frame(t, t.steps.length - 1);
    expect(end.container.querySelector('p[role="status"]')?.textContent ?? "").toMatch(band);
  });

  it("marks the last step on the step bar and nowhere else", () => {
    const t = build();
    expect(t.moments).toEqual([t.steps.length - 1]);
    const { container } = frame(t, 1);
    const ticks = [...container.querySelectorAll('[data-testid="ticks"] > button')];
    expect(ticks.map((x, i) => (/moment/.test(x.className) ? i : -1)).filter((i) => i >= 0)).toEqual([t.steps.length - 1]);
  });

  it("seeks from the move list and from a tick", () => {
    const t = build();
    const { go, container } = frame(t, t.steps.length - 1);
    fireEvent.click([...container.querySelectorAll("aside ol button")].find((b) => b.textContent?.startsWith("1 "))!);
    expect(go).toHaveBeenLastCalledWith(1);
    fireEvent.click(container.querySelector('[data-testid="ticks"]')!.children[0]);
    expect(go).toHaveBeenLastCalledWith(0);
  });

  it("puts the board first, the step bar directly under it, then the board as a table, with no old frame box", () => {
    const t = build();
    const { container } = frame(t, t.steps.length - 1);
    const board = container.querySelector(`[data-kind="${kind}"]`)!;
    const bar = container.querySelector('[role="toolbar"]')!;
    const sum = [...container.querySelectorAll("details > summary")].find((x) => x.textContent === "the board as a table")!;
    expect(board).not.toBeNull();
    expect(after(board, bar)).toBe(true);
    expect(after(bar, sum)).toBe(true);
    expect(sum.textContent).toBe("the board as a table");
    expect(container.querySelector("details table")).not.toBeNull();
    expect(container.querySelector(".e-arena-frame")).toBeNull();
  });
});

describe("the sealed stay sealed in the frame", () => {
  it("blotto draws no allocation before the reveal, in the drawing or the table", () => {
    const { container } = frame(tl(BLOTTO), 2);
    expect(container.textContent).toContain("sealed");
    expect(container.querySelector("details table")?.textContent).not.toMatch(/30|35/);
  });
});

describe("Tesseract in the frame", () => {
  it("leads with the figure, lets the step bar pick the round, and prints the relay's own order", () => {
    const t = tl(table);
    const { container } = frame(t, t.steps.length - 1);
    expect(container.querySelector('[data-testid="tesseract-panel"]')).not.toBeNull();
    expect(container.querySelector('[role="group"][aria-label="Which network"]')).toBeNull();
    expect(container.querySelector("ol")?.textContent).toMatch(/points · table index/);
    expect(container.querySelectorAll("details")).toHaveLength(2);
  });

  it("is a still view without motion: the figure starts flat, never spinning", () => {
    const t = tl(table);
    const { container } = frame(t, 3);
    expect(container.querySelector('[data-testid="graph3d-stage"]')).toBeNull();
  });
});

describe("chess in the frame", () => {
  it("states the squares in words behind the one line", () => {
    const t = chess();
    const { container } = frame(t, 0);
    const cells = [...container.querySelectorAll("details table td")].map((c) => c.textContent);
    expect(cells).toContain("white king");
    expect(cells).toContain("black queen");
    expect(container.querySelector("details table caption")?.textContent).toContain("rank by rank");
  });
});
