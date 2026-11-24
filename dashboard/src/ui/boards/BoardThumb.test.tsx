// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { buildTimeline } from "../../arena";
import { BLOTTO, SPILLWAY } from "../../arenaFixtures";
import { BoardThumb } from "./BoardThumb";

afterEach(cleanup);

const last = (fx: { session: Parameters<typeof buildTimeline>[0]; actions: Parameters<typeof buildTimeline>[1] }) => {
  const t = buildTimeline(fx.session, fx.actions);
  return t.frameAt(t.steps.length - 1);
};

describe("BoardThumb", () => {
  it("draws Spillway's last frame as the vector drawing alone: the winning line, no table, nothing to click", () => {
    const { container } = render(<BoardThumb frame={last(SPILLWAY)} />);
    expect(container.querySelector("[data-testid=spillway-svg]")).toBeTruthy();
    expect(container.querySelector("[data-testid=win-line]")).toBeTruthy();
    expect(container.querySelector("table, button, a, input")).toBeNull();
    expect(container.firstElementChild?.getAttribute("aria-hidden")).toBe("true");
  });

  it("falls back to what the arena shows for a game with no vector drawing, inert", () => {
    const { container } = render(<BoardThumb frame={last(BLOTTO)} />);
    expect(container.querySelector("[data-kind=blotto]")).toBeTruthy();
    expect(container.querySelector("[inert]")).toBeTruthy();
    expect(container.querySelector("svg[data-testid=spillway-svg]")).toBeNull();
  });
});
