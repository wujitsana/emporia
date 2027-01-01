// @vitest-environment jsdom
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Screen, SHOW_AFTER_MS, SLOW_AFTER_MS } from "./Screen";

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const wait = (ms: number) => act(() => vi.advanceTimersByTime(ms));
const said = (el: HTMLElement) => el.querySelector('[role="status"]')!.textContent;

describe("the screen where the dashboard is not", () => {
  it("shows nothing for a fast step, then the line, then says it is taking long", () => {
    const { container } = render(<Screen busy line="Finding your agent…" slow="Longer than usual." />);
    expect(container.textContent).toBe("");
    wait(SHOW_AFTER_MS + 1);
    expect(said(container)).toBe("Finding your agent…");
    wait(SLOW_AFTER_MS);
    expect(said(container)).toBe("Finding your agent…Longer than usual.");
  });

  it("counts from when the wait began, over steps", () => {
    const { container } = render(<Screen busy line="next step" since={performance.now() - SHOW_AFTER_MS} />);
    expect(said(container)).toBe("next step");
  });

  it("shows an error at once, with its reason and one main action", () => {
    const { container } = render(
      <Screen line="Could not." detail="the reason" slow="Longer." action={{ name: "retry", label: "Try again" }} />,
    );
    expect(said(container)).toBe("Could not.the reason");
    wait(SLOW_AFTER_MS + 1);
    expect(said(container)).toBe("Could not.the reason");
    expect(container.querySelectorAll(".e-screen__action.is-main")).toHaveLength(1);
  });
});
