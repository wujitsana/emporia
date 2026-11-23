// @vitest-environment jsdom
/**
 * The navigation follows the dashboard's own width. Every width from 320 to 1600 px gets exactly one
 * layout, and each layout draws all five places without scrolling them.
 */
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SectionTabs, BottomBar, SubNav } from "../AppNav";
import { NAV_MIN_WIDTH, navLayoutFor, watchSubEdges, type NavLayout } from "./navLayout";
import { readSubEdges } from "./navLayout";

afterEach(cleanup);

const WIDTHS = Array.from({ length: (1600 - 320) / 20 + 1 }, (_, i) => 320 + i * 20);
const FIVE = ["Home", "Agora", "Arena", "Messages", "Agent"];

/** What each layout draws its five places with (what AppNav renders, and which of them CSS shows). */
function drawn(layout: NavLayout): string[] {
  const props = { view: "overview" as const, onGoDest: () => {} };
  if (layout === "phone") {
    const { container } = render(<BottomBar {...props} />);
    return [...container.querySelectorAll(".e-bottom-bar__tab")].map((b) => b.getAttribute("aria-label") ?? "");
  }
  const { container } = render(<SectionTabs {...props} variant={layout === "rail" ? "rail" : "horizontal"} />);
  return [...container.querySelectorAll(".e-section-tab")].map((b) => b.getAttribute("aria-label") ?? b.querySelector(".e-section-tab__label")?.textContent ?? "");
}

describe("the width to layout mapping", () => {
  it("gives every width 320 to 1600 px (20 px steps) one of the four layouts", () => {
    for (const w of WIDTHS) expect(["wide", "medium", "rail", "phone"]).toContain(navLayoutFor(w));
  });

  it("only widens as the frame widens, with no gap between the ranges", () => {
    const order: NavLayout[] = ["phone", "rail", "medium", "wide"];
    let last = 0;
    for (let w = 1; w <= 2000; w++) {
      const at = order.indexOf(navLayoutFor(w));
      expect(at).toBeGreaterThanOrEqual(last);
      last = at;
    }
    expect(navLayoutFor(NAV_MIN_WIDTH.rail - 1)).toBe("phone");
    expect(navLayoutFor(NAV_MIN_WIDTH.rail)).toBe("rail");
    expect(navLayoutFor(NAV_MIN_WIDTH.medium - 1)).toBe("rail");
    expect(navLayoutFor(NAV_MIN_WIDTH.medium)).toBe("medium");
    expect(navLayoutFor(NAV_MIN_WIDTH.wide - 1)).toBe("medium");
    expect(navLayoutFor(NAV_MIN_WIDTH.wide)).toBe("wide");
  });

  it("makes all five destinations reachable at every width, without scrolling the main navigation", () => {
    for (const w of WIDTHS) {
      const layout = navLayoutFor(w);
      const names = drawn(layout);
      expect(names, `${w}px (${layout})`).toHaveLength(5);
      // Every layout names the same five places, in the same order.
      expect(names, `${w}px`).toEqual(FIVE);
      cleanup();
    }
  });

  it("falls back to the window's own phone test before the frame has a measured width", () => {
    expect(navLayoutFor(0)).toBe("wide");
    expect(navLayoutFor(0, true)).toBe("phone");
    expect(navLayoutFor(Number.NaN, true)).toBe("phone");
  });

  it("names the sub-tabs the strip cuts off, so the 'more' menu lists them", () => {
    const nav = document.createElement("nav");
    const num = (el: HTMLElement, props: Record<string, number>) =>
      Object.entries(props).forEach(([k, v]) => Object.defineProperty(el, k, { value: v, configurable: true }));
    // Tabs 100 px wide each (Feed, Topics, Rooms, Agents); the strip shows 250 px.
    ["feed", "agora", "rooms", "agents"].forEach((key, i) => {
      const b = document.createElement("button");
      b.className = "e-subnav__tab";
      b.dataset.key = key;
      num(b, { offsetLeft: i * 100, offsetWidth: 100 });
      nav.appendChild(b);
    });
    num(nav, { clientWidth: 250, scrollWidth: 400, scrollLeft: 0 });
    expect(readSubEdges(nav)).toEqual({ left: false, right: true, hidden: ["rooms", "agents"] });
    num(nav, { scrollLeft: 150 });
    expect(readSubEdges(nav)).toEqual({ left: true, right: false, hidden: ["feed", "agora"] });
    num(nav, { clientWidth: 400, scrollLeft: 0 });
    expect(readSubEdges(nav)).toEqual({ left: false, right: false, hidden: [] });
  });

  it("reads the strip again when the web font arrives, and when a tab's own width changes", () => {
    const listeners = new Map<string, () => void>();
    let fontsReady: () => void = () => {};
    const observed: Element[] = [];
    let fire: () => void = () => {};
    class FakeRO {
      constructor(cb: () => void) { fire = cb; }
      observe(el: Element) { observed.push(el); }
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", FakeRO);
    Object.defineProperty(document, "fonts", { configurable: true, value: {
      ready: new Promise<void>((res) => { fontsReady = res; }),
      addEventListener: (n: string, fn: () => void) => listeners.set(n, fn),
      removeEventListener: (n: string) => listeners.delete(n),
    } });
    const nav = document.createElement("nav");
    const tab = document.createElement("button");
    tab.className = "e-subnav__tab";
    nav.appendChild(tab);
    const read = vi.fn();
    const stop = watchSubEdges(nav, read);
    // the strip itself and each tab are watched: a tab that widens with the font moves no edge of the strip
    expect(observed).toEqual([nav, tab]);
    fire();
    expect(read).toHaveBeenCalledTimes(1);
    listeners.get("loadingdone")?.();
    expect(read).toHaveBeenCalledTimes(2);
    fontsReady();
    return Promise.resolve().then(() => Promise.resolve()).then(() => {
      expect(read).toHaveBeenCalledTimes(3);
      stop();
      expect(listeners.has("loadingdone")).toBe(false);
      vi.unstubAllGlobals();
      Reflect.deleteProperty(document, "fonts");
    });
  });

  it("draws the places as words in the rail, with the key and blurb as a hover hint and no number or icon", () => {
    const { container } = render(<SectionTabs view="games" onGoDest={() => {}} variant="rail" />);
    const nav = container.querySelector("nav")!;
    expect(nav.getAttribute("aria-label")).toBe("Places");
    expect(nav.querySelector("[aria-current=page] .e-section-tab__label")?.textContent).toBe("Arena");   // view "games" lives in Arena
    expect(nav.querySelectorAll(".e-section-tab__icon, kbd")).toHaveLength(0);
    const tab = nav.querySelector("[aria-current=page]")!;
    expect(tab.getAttribute("title")).toMatch(/^Arena — key 3\. /);
    const tip = tab.getAttribute("aria-describedby")!;
    expect(container.querySelector(`[id="${tip}"]`)?.textContent).toBe(tab.getAttribute("title"));
  });

  it("labels the strip's overflow button 'more', not a bare number", () => {
    const geometry: Record<string, (el: HTMLElement) => number> = {
      clientWidth: () => 150, scrollWidth: () => 300, scrollLeft: () => 0, offsetWidth: () => 100,
      offsetLeft: (el) => [...(el.parentElement?.children ?? [])].indexOf(el) * 100,
    };
    for (const [k, f] of Object.entries(geometry)) {
      Object.defineProperty(HTMLElement.prototype, k, { configurable: true, get() { return f(this as HTMLElement); }, set() {} });
    }
    const items = ["a", "b", "c"].map((key, i) => ({ key, label: key, title: key, go: () => {}, active: i === 0 }));
    const { container } = render(<SubNav label="Arena" note={null} items={items} />);
    // the second and third tabs are cut off: the button names what it holds, not "2 ▾"
    const more = container.querySelector<HTMLElement>(".e-subnav-more");
    for (const k of Object.keys(geometry)) Reflect.deleteProperty(HTMLElement.prototype, k);
    expect(more?.textContent).toBe("more ▾");
    expect(more?.getAttribute("aria-label")).toBe("2 more sections");
  });

  it("draws the phone bar as words only, the unread count kept on Messages", () => {
    const { container } = render(<BottomBar view="overview" onGoDest={() => {}} badges={{ messages: 3 }} />);
    expect(container.querySelectorAll(".e-bottom-bar__icon")).toHaveLength(0);
    const tabs = [...container.querySelectorAll(".e-bottom-bar__tab")];
    expect(tabs.map((t) => t.querySelector(".e-bottom-bar__label")?.textContent)).toEqual(FIVE);
    expect(tabs[3].querySelector(".e-nav-badge")?.textContent).toBe("3");
    expect(tabs.filter((t) => t.querySelector(".e-nav-badge"))).toHaveLength(1);
  });
});
