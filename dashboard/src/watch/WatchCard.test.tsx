// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WatchCard } from "./WatchCard";

afterEach(cleanup);

const base = {
  section: "spillway", headline: "Spillway", sub: "alpha  v  beta", hero: <div data-testid="hero">board</div>,
  caption: { title: "beta wins · four in a line", quote: { who: "beta", text: "Channel 3 row 4 completes it." } },
  ticks: { count: 11, at: 10, marks: [10] },
  footLeft: "live relay · testnet · from the public record", footRight: "move 11 / 11",
};

describe("WatchCard", () => {
  it("takes a key as soon as it is on screen", async () => {
    // outside act, as a browser renders: nothing flushes the card's effects for the key
    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const was = g.IS_REACT_ACT_ENVIRONMENT;
    g.IS_REACT_ACT_ENVIRONMENT = false;
    const onStep = vi.fn();
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    try {
      await new Promise<void>((done) => {
        new MutationObserver((_, seen) => {
          seen.disconnect();
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft" }));
          done();
        }).observe(host, { childList: true });
        root.render(<WatchCard {...base} onStep={onStep} />);
      });
      expect(onStep).toHaveBeenCalledWith(-1);
    } finally {
      root.unmount();
      host.remove();
      g.IS_REACT_ACT_ENVIRONMENT = was;
    }
  });

  it("draws the words, the hero, the caption bar with the quote, the ticks and the footer", () => {
    render(<WatchCard {...base} />);
    expect(screen.getByText("emporia / experimental playground")).toBeTruthy();
    expect(screen.getByText("spillway")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Spillway" })).toBeTruthy();
    expect(screen.getByTestId("hero")).toBeTruthy();
    expect(screen.getByText("beta wins · four in a line")).toBeTruthy();
    expect(screen.getByText(/beta: “Channel 3 row 4 completes it\.”/)).toBeTruthy();
    expect(document.querySelectorAll("[data-tick]").length).toBe(11);
    expect(document.querySelectorAll("[data-tick][data-on=true]").length).toBe(11);
    expect(document.querySelectorAll("[data-tick][data-now=true]").length).toBe(1);
    expect(document.querySelectorAll("[data-tick][data-mark]").length).toBe(1);
    expect(screen.getByText("live relay · testnet · from the public record")).toBeTruthy();
    expect(screen.getByText("move 11 / 11")).toBeTruthy();
  });

  it("has no buttons, and no controls at all", () => {
    render(<WatchCard {...base} />);
    expect(document.querySelector("button, input, select, textarea, [role=button]")).toBeNull();
  });

  it("space plays or pauses, the arrows step, Esc goes back", () => {
    const onToggle = vi.fn(), onStep = vi.fn(), onBack = vi.fn();
    render(<WatchCard {...base} onToggle={onToggle} onStep={onStep} onBack={onBack} />);
    act(() => { fireEvent.keyDown(window, { key: " ", code: "Space" }); });
    expect(onToggle).toHaveBeenCalledTimes(1);
    act(() => { fireEvent.keyDown(window, { key: "ArrowRight" }); });
    act(() => { fireEvent.keyDown(window, { key: "ArrowLeft" }); });
    expect(onStep.mock.calls).toEqual([[1], [-1]]);
    act(() => { fireEvent.keyDown(window, { key: "Escape" }); });
    expect(onBack).toHaveBeenCalledTimes(1);
    // a chord is the browser's
    act(() => { fireEvent.keyDown(window, { key: "ArrowRight", metaKey: true }); });
    expect(onStep).toHaveBeenCalledTimes(2);
  });

  it("stops listening when it goes", () => {
    const onBack = vi.fn();
    const { unmount } = render(<WatchCard {...base} onBack={onBack} />);
    unmount();
    act(() => { fireEvent.keyDown(window, { key: "Escape" }); });
    expect(onBack).not.toHaveBeenCalled();
  });

  it("leaves out the caption and the ticks when it has none (a hero of its own, like the map later)", () => {
    render(<WatchCard {...base} caption={null} ticks={null} />);
    expect(document.querySelector("[data-tick]")).toBeNull();
    expect(screen.queryByText("beta wins · four in a line")).toBeNull();
  });
});
