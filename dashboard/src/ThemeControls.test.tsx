// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Theme, Tint } from "./themeConfig";
import { ThemeCompact, ThemePanelBody } from "./ThemeControls";

afterEach(cleanup);

function setup(theme: Theme, base?: "theme-light" | "theme-dark", tint: Tint = "tint-green") {
  const onTheme = vi.fn();
  const onTint = vi.fn();
  render(<ThemePanelBody theme={theme} base={base} tint={tint} onTheme={onTheme} onTint={onTint} />);
  return { onTheme, onTint };
}

const stops = () => screen.getAllByRole("radio");
const states = () => stops().map((s) => s.getAttribute("aria-checked"));

describe("the theme control", () => {
  it("has three columns in order: mode circle, the three-way switch, accent circle", () => {
    setup("theme-light");
    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(2);
    expect(buttons[0].getAttribute("aria-label")).toBe("Theme: switch to dark");
    expect(buttons[1].getAttribute("aria-label")).toBe("Accent color: Green, click to cycle");
    expect(buttons[0].className).toContain("e-theme-circle--mode");
    expect(buttons[1].className).toContain("e-theme-circle--accent");
    expect(screen.getByRole("radiogroup", { name: "Vivid or pastel" })).toBeTruthy();
    expect(stops().map((s) => s.getAttribute("aria-label"))).toEqual(["Off (light)", "Pastel", "Vivid"]);
  });

  it("the mode circle swaps light and dark, and from vivid or pastel leaves for the other of the last two", () => {
    const a = setup("theme-dark");
    const mode = screen.getByLabelText("Theme: switch to light");
    expect(mode.getAttribute("title")).toBe("switch to light");
    fireEvent.click(mode);
    expect(a.onTheme).toHaveBeenCalledWith("theme-light");
    cleanup();
    const b = setup("theme-vivid", "theme-light");
    fireEvent.click(screen.getByLabelText("Theme: switch to dark"));
    expect(b.onTheme).toHaveBeenCalledWith("theme-dark");
    cleanup();
    const c = setup("theme-pastel", "theme-dark");
    fireEvent.click(screen.getByLabelText("Theme: switch to light"));
    expect(c.onTheme).toHaveBeenCalledWith("theme-light");
  });

  it("the mode circle shows the opposite of the current mode (where a click goes)", () => {
    setup("theme-dark");
    expect(screen.getByLabelText("Theme: switch to light").getAttribute("data-mode")).toBe("theme-light");
    cleanup();
    setup("theme-light");
    expect(screen.getByLabelText("Theme: switch to dark").getAttribute("data-mode")).toBe("theme-dark");
    cleanup();
    setup("theme-vivid", "theme-dark");
    expect(screen.getByLabelText("Theme: switch to light").getAttribute("data-mode")).toBe("theme-light");
  });

  it("the tint circle goes to the next tint, wrapping to green after cream", () => {
    const a = setup("theme-light", "theme-light", "tint-green");
    fireEvent.click(screen.getByLabelText("Accent color: Green, click to cycle"));
    expect(a.onTint).toHaveBeenCalledWith("tint-blue");
    cleanup();
    const b = setup("theme-light", "theme-light", "tint-cream");
    fireEvent.click(screen.getByLabelText("Accent color: Cream, click to cycle"));
    expect(b.onTint).toHaveBeenCalledWith("tint-green");
  });

  it("the compact (header / phone) control has the same controls", () => {
    render(<ThemeCompact theme="theme-vivid" tint="tint-blue" onTheme={() => {}} onTint={() => {}} />);
    expect(screen.getAllByRole("button")).toHaveLength(2);
    expect(stops()).toHaveLength(3);
  });
});

describe("the three-way switch (off, pastel, vivid)", () => {
  it("shows which stop is on, with a title that says where a click goes", () => {
    setup("theme-light");
    expect(states()).toEqual(["true", "false", "false"]);
    expect(stops().map((s) => s.getAttribute("title"))).toEqual(["light (vivid and pastel off)", "pastel off (click for pastel)", "vivid off (click for vivid)"]);
    cleanup();
    setup("theme-vivid", "theme-dark");
    expect(states()).toEqual(["false", "false", "true"]);
    expect(stops()[2].getAttribute("title")).toBe("vivid on (click for dark)");
    cleanup();
    setup("theme-pastel", "theme-dark");
    expect(states()).toEqual(["false", "true", "false"]);
    expect(stops()[1].getAttribute("title")).toBe("pastel on (click for dark)");
    expect(stops()[0].getAttribute("aria-label")).toBe("Off (dark)");
  });

  it("each stop chooses its theme; pastel and vivid are exclusive and off returns to the last of light / dark", () => {
    const a = setup("theme-light", "theme-light");
    fireEvent.click(stops()[2]);
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.click(stops()[1]);
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-pastel");
    cleanup();
    const b = setup("theme-pastel", "theme-dark");
    fireEvent.click(stops()[2]);
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.click(stops()[0]);
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-dark");
    fireEvent.click(stops()[1]);   // the stop that is on turns off
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-dark");
    cleanup();
    const c = setup("theme-vivid", "theme-light");
    fireEvent.click(stops()[1]);
    expect(c.onTheme).toHaveBeenLastCalledWith("theme-pastel");
  });

  it("the track is filled with the tint and the knob is the vivid ink when vivid is on, outlined with a tint knob when off", () => {
    setup("theme-vivid", "theme-light", "tint-green");
    const track = document.querySelector(".e-switch3__track") as HTMLElement;
    const knobOn = document.querySelector(".e-switch__knob") as HTMLElement;
    expect(track.style.background).not.toBe("transparent");
    expect(track.style.color).toBe(knobOn.style.background);   // the outline is the ink, as the page is the tint
    cleanup();
    setup("theme-light", "theme-light", "tint-green");
    const off = document.querySelector(".e-switch3__track") as HTMLElement;
    const knobOff = document.querySelector(".e-switch__knob") as HTMLElement;
    expect(off.style.background).toBe("transparent");
    expect(knobOff.style.background).not.toBe(knobOn.style.background);
  });

  it("on pastel the track outline and the knob are black (the pastel ink); on light the tint, on vivid the vivid ink", () => {
    for (const tint of ["tint-green", "tint-blue", "tint-charcoal"] as const) {
      setup("theme-pastel", "theme-light", tint);
      const track = document.querySelector(".e-switch3__track") as HTMLElement;
      const knob = document.querySelector(".e-switch__knob") as HTMLElement;
      expect(track.style.color, tint).toBe("rgb(0, 0, 0)");
      expect(knob.style.background, tint).toBe("rgb(0, 0, 0)");
      expect(track.style.background, tint).toBe("transparent");
      cleanup();
    }
    setup("theme-light", "theme-light", "tint-blue");
    expect((document.querySelector(".e-switch3__track") as HTMLElement).style.color).not.toBe("rgb(0, 0, 0)");
  });

  it("is one tab stop (the stop that is on) and the arrow keys, Home and End move and choose", () => {
    const a = setup("theme-light", "theme-light");
    expect(stops().map((s) => s.tabIndex)).toEqual([0, -1, -1]);
    const group = screen.getByRole("radiogroup");
    fireEvent.keyDown(group, { key: "ArrowRight" });
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-pastel");
    fireEvent.keyDown(group, { key: "ArrowLeft" });   // from off wraps to vivid
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.keyDown(group, { key: "End" });
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.keyDown(group, { key: "Home" });
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-light");
    cleanup();
    const b = setup("theme-pastel", "theme-dark");
    expect(stops().map((s) => s.tabIndex)).toEqual([-1, 0, -1]);
    fireEvent.keyDown(screen.getByRole("radiogroup"), { key: "ArrowRight" });
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.keyDown(screen.getByRole("radiogroup"), { key: "a" });
    expect(b.onTheme).toHaveBeenCalledTimes(1);
  });

  it("the knob lives inside the track, at 13px steps within its 40px inner width, so the 44px stops never move it outside", () => {
    setup("theme-light");
    const knob = document.querySelector(".e-switch__knob") as HTMLElement;
    expect(knob.parentElement?.className).toBe("e-switch3__track");
    const css = (globalThis as unknown as { process: { getBuiltinModule(m: string): { readFileSync(p: string, e: "utf8"): string } } })
      .process.getBuiltinModule("node:fs").readFileSync(`${(globalThis as unknown as { process: { cwd(): string } }).process.cwd()}/src/dashboard.css`, "utf8");
    // centered: top 3px in the 16px track (3 + 10 + 3); left 3px + 0 / 13 / 26px + 10px wide = 13 / 26 / 39px, inside the 41px to the
    // track's right border (a real layout is not available in jsdom)
    expect(css).toMatch(/\.e-switch__knob \{\s*position: absolute; top: 2px; left: 2px; width: 10px;/);
    expect(css).toContain('.e-switch3[data-stop="1"] .e-switch__knob { transform: translateX(13px); }');
    expect(css).toContain('.e-switch3[data-stop="2"] .e-switch__knob { transform: translateX(26px); }');
    // the phone block draws the same 42 x 16 track in the middle of the 132px group and leaves the knob alone
    expect(css).toContain(".e-switch3__track { inset: 14px 45px; }");
    expect(css).not.toMatch(/--pitch|--pad|--knob-top/);
  });

  it("the stops are 44px targets on a phone (dashboard.css: 3 x 44px, a 44px tall group)", () => {
    const css = (globalThis as unknown as { process: { getBuiltinModule(m: string): { readFileSync(p: string, e: "utf8"): string } } })
      .process.getBuiltinModule("node:fs").readFileSync(`${(globalThis as unknown as { process: { cwd(): string } }).process.cwd()}/src/dashboard.css`, "utf8");
    expect(css).toMatch(/@media \(max-width: 700px\), \(pointer: coarse\) \{\s*\.e-switch3 \{[^}]*width: 132px; height: 44px;/);
  });
});
