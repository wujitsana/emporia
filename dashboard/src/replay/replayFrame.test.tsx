// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { buildTimeline } from "../arena";
import { SPILLWAY } from "../arenaFixtures";
import { ArenaFrame } from "../ui/ArenaFrames";
import { ReplayFrame } from "./ReplayFrame";
import type { Replay } from "./useReplay";

afterEach(cleanup);

type Fs = { readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const read = (rel: string) => (proc.getBuiltinModule("node:fs") as Fs).readFileSync(`${proc.cwd()}/src/${rel}`, "utf8");

const timeline = buildTimeline(SPILLWAY.session, SPILLWAY.actions);
const msg = (id: string, agent: string, content: string) => ({ message_id: id, agent_id: agent, content, created_at: "2026-01-01T00:00:00Z" }) as never;

function frame(at: number, over: Partial<Replay> = {}) {
  const go = vi.fn();
  const replay: Replay = { at, last: timeline.steps.length - 1, pinned: true, playing: false, speed: 1, setSpeed: vi.fn(), go, toggle: vi.fn(), latest: vi.fn(), ...over };
  const said = new Map([[2, [msg("m1", "alpha", "hold the left")]]]);
  const utils = render(
    <ReplayFrame replay={replay} steps={timeline.steps} moments={timeline.moments} said={said} opened={{}} book={undefined} status="step"
      board={<ArenaFrame frame={timeline.frameAt(at)} book={undefined} part="main" />}
      boardFoot={<ArenaFrame frame={timeline.frameAt(at)} book={undefined} part="foot" />} />,
  );
  return { go, replay, ...utils };
}

describe("the replay frame", () => {
  it("puts the board first, then the step bar, with this move and the moves beside it", () => {
    const { container } = frame(3);
    const stage = container.querySelector("section")!;
    expect(stage.querySelector('[data-kind="spillway"]')).not.toBeNull();
    expect(stage.querySelector('[role="toolbar"]')).not.toBeNull();
    expect(stage.querySelector('[data-kind="spillway"]')!.compareDocumentPosition(stage.querySelector('[role="toolbar"]')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(container.querySelector("aside")?.textContent).toContain("This move");
    expect(container.querySelector("aside")?.textContent).toContain("moves · click to seek");
  });

  it("puts the step bar directly under the board, before the key and the board as a table", () => {
    const { container } = frame(3);
    const after = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const svg = container.querySelector("svg")!, bar = container.querySelector('[role="toolbar"]')!, sum = container.querySelector("summary")!;
    expect(after(svg, bar)).toBe(true);
    expect(after(bar, sum)).toBe(true);
    expect(container.querySelectorAll("svg[data-testid=spillway-svg]")).toHaveLength(1);
  });

  it("names every transport button and gives the speed as three segments", () => {
    frame(1);
    for (const n of ["Previous move", "Next move", "Play replay", "Jump to latest", "Speed 1x", "Speed 2x", "Speed 4x"]) expect(screen.getByRole("button", { name: n }), n).toBeTruthy();
    expect(screen.getByRole("button", { name: "Speed 1x" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("seeks from the move list, from a tick and from the arrow keys", () => {
    const { go } = frame(3);
    fireEvent.click(screen.getAllByRole("button").find((b) => b.textContent?.startsWith("2 "))!);
    expect(go).toHaveBeenLastCalledWith(2);
    fireEvent.click(screen.getByTestId("ticks").children[1]);
    expect(go).toHaveBeenLastCalledWith(1);
    fireEvent.keyDown(screen.getByRole("toolbar"), { key: "ArrowRight" });
    expect(go).toHaveBeenLastCalledWith(4);
    fireEvent.keyDown(screen.getByRole("toolbar"), { key: "ArrowLeft" });
    expect(go).toHaveBeenLastCalledWith(2);
  });

  it("marks the step on screen in the list and the ticks where something was said", () => {
    const { container } = frame(2);
    expect(container.querySelector("[aria-current=step]")?.textContent).toMatch(/^2 /);
    const ticks = [...screen.getByTestId("ticks").children];
    expect(ticks[2].className).toMatch(/talk/);
    expect(ticks[3].className).not.toMatch(/talk/);
    expect(container.querySelector('[data-testid="said-now"]')?.textContent).toContain("hold the left");
  });

  it("marks the last step as a moment of a finished game, none while it runs", () => {
    expect(timeline.moments).toEqual([timeline.steps.length - 1]);
    const { container } = frame(1);
    const ticks = [...container.querySelectorAll('[data-testid="ticks"] > button')];
    expect(ticks[ticks.length - 1].className).toMatch(/moment/);
  });
});

describe("the Spillway board in the frame", () => {
  it("draws the N SHUT marker over the shut channel, once", () => {
    const { container } = frame(4);
    const marker = container.querySelectorAll('[data-testid="shut-marker"]');
    expect(marker).toHaveLength(1);
    expect(marker[0].textContent).toBe("4 shut");
  });

  it("rings the last move, and draws the win line and the band only at the end", () => {
    const mid = frame(3);
    expect(mid.container.querySelectorAll('[data-testid="last-move"]')).toHaveLength(1);
    expect(mid.container.querySelector('[data-testid="win-line"]')).toBeNull();
    expect(mid.container.querySelector('[role="status"]')).toBeNull();
    cleanup();
    const end = frame(timeline.steps.length - 1);
    expect(end.container.querySelector('[data-testid="win-line"]')).not.toBeNull();
    expect(end.container.querySelector('[data-testid="last-move"]')).toBeNull();
    expect(end.container.querySelector('p[role="status"]')?.textContent).toContain("alpha wins with four in a line");
  });

  it("carries the move number in the cell corner and a text alternative behind one line", () => {
    const { container } = frame(4);
    const nums = [...container.querySelectorAll("svg text")].map((t) => t.textContent);
    expect(nums).toEqual(expect.arrayContaining(["1", "2", "3", "4"]));
    expect(container.querySelector("summary")?.textContent).toBe("the board as a table");
    expect(container.querySelector("details table")).not.toBeNull();
  });
});

/** The css with each block that opens with `head` removed (braces balanced). */
function withoutBlock(css: string, head: string): string {
  let out = css;
  for (let i = out.indexOf(head); i >= 0; i = out.indexOf(head)) {
    let depth = 0, j = i + head.length - 1;
    for (; j < out.length; j++) { if (out[j] === "{") depth++; else if (out[j] === "}" && --depth === 0) break; }
    out = out.slice(0, i) + out.slice(j + 1);
  }
  return out;
}

describe("the board's height", () => {
  it("is capped by the visible height on desktop, and keeps the phone's full width", () => {
    const css = read("ui/boards/SpillwaySvg.module.css");
    expect(css).toMatch(/@media \(min-width: 900px\) \{ \.svg \{ max-height: max\(18rem, calc\(100dvh - 38rem\)\); \} \}/);
    expect(css).toMatch(/\.svg \{[^}]*width: 100%;[^}]*height: auto;[^}]*max-height: 62vh/);
  });
});

describe("motion", () => {
  it("animates only when the viewer allows motion", () => {
    for (const rel of ["ui/boards/SpillwaySvg.module.css", "replay/frame.module.css"]) {
      const css = read(rel);
      const outside = withoutBlock(css, "@media (prefers-reduced-motion: no-preference) {").replace(/@keyframes [\w-]+ \{[^]*?\}\s*\}/g, "");
      expect(outside, rel).not.toMatch(/animation\s*:/);
      expect(css, rel).toMatch(/prefers-reduced-motion: no-preference/);
    }
    expect(read("replay/transport.module.css")).toMatch(/prefers-reduced-motion: reduce\) \{ \.tick::before \{ transition: none/);
  });

  it("is off in capture mode, which stops every animation and transition", () => {
    expect(read("dashboard.css")).toMatch(/\.e-capture \*::after \{[^}]*animation[^}]*none/s);
  });
});
