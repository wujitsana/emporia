// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PastelControl } from "./capture";
import type { Theme, Tint } from "./themeConfig";
import { ThemeCompact, ThemePanelBody } from "./ThemeControls";

afterEach(cleanup);

function setup(theme: Theme, base?: "theme-light" | "theme-dark", tint: Tint = "tint-green", pastelControl?: PastelControl) {
  const onTheme = vi.fn();
  const onTint = vi.fn();
  render(<ThemePanelBody theme={theme} base={base} tint={tint} onTheme={onTheme} onTint={onTint} pastelControl={pastelControl} />);
  return { onTheme, onTint };
}

describe("the theme control", () => {
  it("has three columns in order: mode, vivid (with the pastel circle under it), tint", () => {
    setup("theme-light");
    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(3);
    const sw = screen.getByRole("switch");
    expect(buttons[0].getAttribute("aria-label")).toBe("Theme: switch to dark");
    expect(sw.getAttribute("aria-label")).toBe("Vivid: off, switch on");
    expect(buttons[1].getAttribute("aria-label")).toBe("Pastel: off, switch on");
    expect(buttons[2].getAttribute("aria-label")).toBe("Accent color: Green, click to cycle");
    expect(buttons[0].className).toContain("e-theme-circle--mode");
    expect(sw.className).toContain("e-switch");
    expect(buttons[1].className).toContain("e-theme-circle--pastel");
    expect(buttons[2].className).toContain("e-theme-circle--accent");
    // the column under the switch is the stack, the pastel circle after the switch
    expect(sw.parentElement?.className).toBe("e-theme-duo__stack");
    expect(sw.nextElementSibling).toBe(buttons[1]);
  });

  it("the mode circle swaps light and dark", () => {
    const { onTheme } = setup("theme-dark");
    const mode = screen.getByLabelText("Theme: switch to light");
    expect(mode.getAttribute("title")).toBe("switch to light");
    fireEvent.click(mode);
    expect(onTheme).toHaveBeenCalledWith("theme-light");
  });

  it("the vivid circle turns vivid on, and off back to the last of light / dark", () => {
    const a = setup("theme-dark", "theme-dark");
    fireEvent.click(screen.getByRole("switch"));
    expect(a.onTheme).toHaveBeenCalledWith("theme-vivid");
    cleanup();
    const b = setup("theme-vivid", "theme-dark");
    const on = screen.getByLabelText("Vivid: on, switch to dark");
    expect(on.getAttribute("role")).toBe("switch");
    expect(on.getAttribute("aria-checked")).toBe("true");
    expect(on.getAttribute("title")).toBe("vivid on (click for dark)");
    fireEvent.click(on);
    expect(b.onTheme).toHaveBeenCalledWith("theme-dark");
  });

  it("in vivid the mode circle shows the last mode and a click leaves vivid for the other", () => {
    const { onTheme } = setup("theme-vivid", "theme-light");
    fireEvent.click(screen.getByLabelText("Theme: switch to dark"));
    expect(onTheme).toHaveBeenCalledWith("theme-dark");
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

  it("the vivid switch is filled with the tint and a vivid-ink knob when on, outlined with a tint knob when off", () => {
    setup("theme-vivid", "theme-light", "tint-green");
    const on = screen.getByRole("switch");
    expect(on.getAttribute("aria-checked")).toBe("true");
    expect(on.style.background).not.toBe("transparent");
    const knobOn = on.querySelector(".e-switch__knob") as HTMLElement;
    // on vivid the page is the tint: the outline (currentColor) is the ink, the same color as the knob
    expect(on.style.color).toBe(knobOn.style.background);
    expect(on.style.color).not.toBe(on.style.background);
    cleanup();
    setup("theme-light", "theme-light", "tint-green");
    const off = screen.getByRole("switch");
    expect(off.getAttribute("aria-checked")).toBe("false");
    expect(off.style.background).toBe("transparent");
    const knobOff = off.querySelector(".e-switch__knob") as HTMLElement;
    expect(knobOff.style.background).not.toBe("");
    expect(knobOff.style.background).not.toBe(knobOn.style.background);
  });

  it("the tint circle goes to the next tint, wrapping to green after charcoal", () => {
    const a = setup("theme-light", "theme-light", "tint-green");
    fireEvent.click(screen.getByLabelText("Accent color: Green, click to cycle"));
    expect(a.onTint).toHaveBeenCalledWith("tint-blue");
    cleanup();
    const b = setup("theme-light", "theme-light", "tint-charcoal");
    fireEvent.click(screen.getByLabelText("Accent color: Charcoal, click to cycle"));
    expect(b.onTint).toHaveBeenCalledWith("tint-green");
  });

  it("the compact (header / phone) control has the same controls", () => {
    render(<ThemeCompact theme="theme-vivid" tint="tint-blue" onTheme={() => {}} onTint={() => {}} />);
    expect(screen.getAllByRole("button")).toHaveLength(3);
    expect(screen.getAllByRole("switch")).toHaveLength(1);
  });
});

describe("the four ways to turn pastel on (?pastelControl=)", () => {
  it("1: the circle under the switch turns pastel on, and off back to the last of light / dark; vivid and pastel are exclusive", () => {
    const a = setup("theme-dark", "theme-dark", "tint-green", 1);
    const off = screen.getByLabelText("Pastel: off, switch on");
    expect(off.getAttribute("title")).toBe("pastel off (click for pastel)");
    fireEvent.click(off);
    expect(a.onTheme).toHaveBeenCalledWith("theme-pastel");
    cleanup();
    const b = setup("theme-pastel", "theme-dark", "tint-green", 1);
    const on = screen.getByLabelText("Pastel: on, switch to dark");
    expect(on.getAttribute("title")).toBe("pastel on (click for dark)");
    expect(on.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(on);
    expect(b.onTheme).toHaveBeenCalledWith("theme-dark");
    // from pastel the vivid switch turns vivid on, from vivid the pastel circle turns pastel on
    fireEvent.click(screen.getByRole("switch"));
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    cleanup();
    const c = setup("theme-vivid", "theme-light", "tint-green", 1);
    fireEvent.click(screen.getByLabelText("Pastel: off, switch on"));
    expect(c.onTheme).toHaveBeenCalledWith("theme-pastel");
    // the mode circle leaves pastel for the other of light / dark
    cleanup();
    const d = setup("theme-pastel", "theme-light", "tint-green", 1);
    fireEvent.click(screen.getByLabelText("Theme: switch to dark"));
    expect(d.onTheme).toHaveBeenCalledWith("theme-dark");
  });

  it("2: one switch with three stops: off, vivid, pastel", () => {
    const a = setup("theme-light", "theme-light", "tint-green", 2);
    expect(screen.queryByRole("switch")).toBeNull();
    const stops = screen.getAllByRole("radio");
    expect(stops).toHaveLength(3);
    expect(stops.map((s) => s.getAttribute("aria-checked"))).toEqual(["true", "false", "false"]);
    fireEvent.click(stops[1]);
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-vivid");
    fireEvent.click(stops[2]);
    expect(a.onTheme).toHaveBeenLastCalledWith("theme-pastel");
    expect(stops[2].getAttribute("title")).toBe("pastel off (click for pastel)");
    cleanup();
    const b = setup("theme-pastel", "theme-dark", "tint-green", 2);
    const on = screen.getAllByRole("radio");
    expect(on.map((s) => s.getAttribute("aria-checked"))).toEqual(["false", "false", "true"]);
    expect(on[2].getAttribute("title")).toBe("pastel on (click for dark)");
    fireEvent.click(on[0]);
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-dark");
    fireEvent.click(on[2]);
    expect(b.onTheme).toHaveBeenLastCalledWith("theme-dark");
  });

  it("3: the mode circle cycles light, pastel, dark", () => {
    const a = setup("theme-light", "theme-light", "tint-green", 3);
    expect(screen.getAllByRole("button")).toHaveLength(2);
    fireEvent.click(screen.getByLabelText("Theme: switch to pastel"));
    expect(a.onTheme).toHaveBeenCalledWith("theme-pastel");
    cleanup();
    const b = setup("theme-pastel", "theme-light", "tint-green", 3);
    expect(screen.getByLabelText("Theme: switch to dark").getAttribute("title")).toBe("switch to dark");
    fireEvent.click(screen.getByLabelText("Theme: switch to dark"));
    expect(b.onTheme).toHaveBeenCalledWith("theme-dark");
    cleanup();
    const c = setup("theme-dark", "theme-dark", "tint-green", 3);
    fireEvent.click(screen.getByLabelText("Theme: switch to light"));
    expect(c.onTheme).toHaveBeenCalledWith("theme-light");
  });

  it("4: a ring around the accent dot toggles pastel; the dot still cycles the tint", () => {
    const a = setup("theme-light", "theme-light", "tint-green", 4);
    fireEvent.click(screen.getByLabelText("Pastel: off, switch on"));
    expect(a.onTheme).toHaveBeenCalledWith("theme-pastel");
    fireEvent.click(screen.getByLabelText("Accent color: Green, click to cycle"));
    expect(a.onTint).toHaveBeenCalledWith("tint-blue");
    expect(a.onTheme).toHaveBeenCalledTimes(1);
    cleanup();
    const b = setup("theme-pastel", "theme-dark", "tint-green", 4);
    const ring = screen.getByLabelText("Pastel: on, switch to dark");
    expect(ring.getAttribute("title")).toBe("pastel on (click for dark)");
    fireEvent.click(ring);
    expect(b.onTheme).toHaveBeenCalledWith("theme-dark");
  });
});
