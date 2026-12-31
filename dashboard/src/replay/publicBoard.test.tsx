// @vitest-environment jsdom
/** The public page's board: the one playback, motion only for what is new, and nothing sealed ahead of its step. */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Board } from "../../relayPage/Board";
import { AUCTION, BLOTTO } from "../arenaFixtures";
import { STEP_MS } from "./useReplay";

const reduce = (matches: boolean) => vi.stubGlobal("matchMedia", (query: string) => ({ matches, media: query, addEventListener() {}, removeEventListener() {} }));
const page = (game: typeof BLOTTO) => render(<Board game={{ session: game.session, actions: game.actions, talk: [] }} />);
const at = (c: HTMLElement) => [...c.querySelectorAll('[role="status"]')].map((e) => e.textContent).find((t) => t?.startsWith("step "));
const press = (label: string) => fireEvent.click(screen.getByRole("button", { name: label }));
const tick = () => act(() => { vi.advanceTimersByTime(STEP_MS); });

beforeEach(() => { vi.useFakeTimers(); reduce(false); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("the public page's playback", () => {
  it("opens on the finished board, still; play starts over and steps to the end", () => {
    const { container } = page(BLOTTO);
    const last = BLOTTO.actions.length;
    expect(at(container)).toBe(`step ${last} of ${last}`);
    expect(vi.getTimerCount()).toBe(0);
    press("Play replay");
    expect(at(container)).toBe(`step 0 of ${last}`);
    for (let i = 0; i <= last; i++) tick();
    expect(at(container)).toBe(`step ${last} of ${last}`);
    expect(screen.getByRole("button", { name: "Play replay" })).toBeTruthy();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("steps with the arrows, once per press, from the page or the step bar", () => {
    const { container } = page(BLOTTO);
    const last = BLOTTO.actions.length;
    fireEvent.keyDown(document.body, { key: "ArrowLeft" });
    expect(at(container)).toBe(`step ${last - 1} of ${last}`);
    fireEvent.keyDown(screen.getByRole("toolbar"), { key: "ArrowLeft" });
    expect(at(container)).toBe(`step ${last - 2} of ${last}`);
  });

  it("draws nothing of a move before the step that opens it", () => {
    // each step's board, played, against a timeline that only knows the actions up to that step
    for (const game of [BLOTTO, AUCTION]) {
      const played = page(game);
      press("Play replay");
      for (let i = 0; i < game.actions.length; i++) {
        const shown = played.container.querySelector(".pb-stage")!.textContent;
        const cut = render(<Board game={{ session: { ...game.session, status: "active" }, actions: game.actions.slice(0, i), talk: [] }} />);
        expect(shown, `step ${i}`).toBe(cut.container.querySelector(".pb-stage")!.textContent);
        cut.unmount();
        tick();
      }
      cleanup();
    }
  });

  it("leaves no timer when it goes away or the page is hidden", () => {
    const shown = page(BLOTTO);
    press("Play replay");
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    shown.unmount();
    expect(vi.getTimerCount()).toBe(0);
    page(BLOTTO);
    press("Play replay");
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(vi.getTimerCount()).toBe(0);
    vi.restoreAllMocks();
  });

  it("lets things move only for a viewer who allows it", () => {
    expect(page(BLOTTO).container.querySelector(".pb-stage > [data-motion]")).not.toBeNull();
    cleanup();
    reduce(true);
    expect(page(BLOTTO).container.querySelector("[data-motion]")).toBeNull();
  });
});

describe("the board's room", () => {
  /** jsdom lays nothing out: the box is as tall as its words are long, or as tall as it was told to be. */
  const tall = () => {
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(360);
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
      return Math.max(parseInt(this.style.minHeight || "0", 10), this.textContent?.length ?? 0);
    });
  };
  afterEach(() => vi.restoreAllMocks());

  it("is the finished board's from the first step to the last, so the controls stay put", () => {
    tall();
    const { container } = page(AUCTION);
    const box = container.querySelector<HTMLElement>(".pb-stage > div")!;
    const finished = box.style.minHeight;
    expect(parseInt(finished, 10)).toBeGreaterThan(0);
    press("Play replay");
    for (let i = 0; i <= AUCTION.actions.length; i++) { expect(box.style.minHeight, `step ${i}`).toBe(finished); tick(); }
  });
});

describe("the step bar", () => {
  it("has no circular button on the public page, and a speed button that goes round", () => {
    page(BLOTTO);
    expect(screen.queryByRole("button", { name: "Jump to latest" })).toBeNull();
    press("Playback speed 1x, change to 2x");
    press("Playback speed 2x, change to 4x");
    press("Playback speed 4x, change to 1x");
    expect(screen.getByRole("button", { name: "Speed 1x" }).getAttribute("aria-pressed")).toBe("true");
  });
});
