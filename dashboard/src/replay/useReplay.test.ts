// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { STEP_MS, useReplay } from "./useReplay";

/** The hook with the address held in state, as the route holds it. */
function host(total: number, initial: number | null, followLive = false) {
  const seen: (number | null)[] = [];
  const hook = renderHook(() => {
    const [step, setStep] = useState<number | null>(initial);
    const replay = useReplay({ total, step, followLive, onStep: (n) => { seen.push(n); setStep(n); } });
    return { replay, step };
  });
  return { hook, seen, now: () => hook.result.current };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe("useReplay", () => {
  it("follows the end of the log when the address names no step", () => {
    const h = host(6, null);
    expect(h.now().replay.at).toBe(5);
    expect(h.now().replay.pinned).toBe(false);
  });

  it("starts at the step the address names, kept inside the log", () => {
    expect(host(6, 3).now().replay.at).toBe(3);
    expect(host(6, 3).now().replay.pinned).toBe(true);
    expect(host(6, 99).now().replay.at).toBe(5);
    expect(host(6, -2).now().replay.at).toBe(5);
  });

  it("plays one step per tick, writing each to the address, and stops at the end", () => {
    const h = host(4, 0);
    act(() => h.now().replay.toggle());
    expect(h.now().replay.playing).toBe(true);
    act(() => { vi.advanceTimersByTime(STEP_MS); });
    expect(h.now().replay.at).toBe(1);
    act(() => { vi.advanceTimersByTime(STEP_MS * 5); });
    expect(h.now().replay.at).toBe(3);
    expect(h.now().replay.playing).toBe(false);
    expect(h.seen).toEqual([1, 2, 3]);
  });

  it("pauses where it is, and a seek pauses too", () => {
    const h = host(8, 0);
    act(() => h.now().replay.toggle());
    act(() => { vi.advanceTimersByTime(STEP_MS * 2); });
    act(() => h.now().replay.toggle());
    expect(h.now().replay.playing).toBe(false);
    act(() => { vi.advanceTimersByTime(STEP_MS * 3); });
    expect(h.now().replay.at).toBe(2);
    act(() => h.now().replay.toggle());
    act(() => h.now().replay.go(6));
    expect(h.now().replay.playing).toBe(false);
    expect(h.now().replay.at).toBe(6);
  });

  it("steps twice and four times as fast at 2x and 4x", () => {
    for (const speed of [2, 4] as const) {
      const h = host(20, 0);
      act(() => h.now().replay.setSpeed(speed));
      act(() => h.now().replay.toggle());
      act(() => { vi.advanceTimersByTime(STEP_MS); });
      expect(h.now().replay.at).toBe(speed);
    }
  });

  it("plays from the start when asked at the end, and 'latest' goes back to following", () => {
    const h = host(3, 2);
    act(() => h.now().replay.toggle());
    expect(h.seen[0]).toBe(0);
    act(() => { vi.advanceTimersByTime(STEP_MS); });
    expect(h.now().replay.at).toBe(1);
    act(() => h.now().replay.latest());
    expect(h.now().replay.playing).toBe(false);
    expect(h.now().step).toBeNull();
    expect(h.now().replay.at).toBe(2);
  });

  it("a live match goes back to following when it reaches the last step", () => {
    const h = host(3, 0, true);
    act(() => h.now().replay.go(2));
    expect(h.seen).toEqual([null]);
    expect(h.now().replay.pinned).toBe(false);
  });

  it("leaves no timer behind when it unmounts while playing", () => {
    const h = host(5, 0);
    act(() => h.now().replay.toggle());
    h.hook.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
