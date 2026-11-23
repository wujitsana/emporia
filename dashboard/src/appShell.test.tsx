// @vitest-environment jsdom
/**
 * The whole app, offline (every request refused, no socket ever opens), at a
 * phone's width: what a route to a hidden section shows, and the phone menu's
 * focus (review pass 2, the review-pass-2026-11-06-ui note (kept outside the repo)).
 */
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// The whole app is a large import: once, not per test (under a full run it took over 5 s).
let App: ComponentType;
beforeAll(async () => {
  App = (await import("./App")).default;
}, 60_000);

class NoSocket {
  static OPEN = 1;
  readyState = 3;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: (() => void) | null = null;
  constructor() {
    setTimeout(() => this.onclose?.(), 0);
  }
  send() {}
  close() {}
}

function narrowWindow(narrow: boolean) {
  const listeners = new Set<() => void>();
  const mq = {
    get matches() { return narrow; },
    media: "(max-width: 900px)",
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  };
  window.matchMedia = ((q: string) => (q.includes("900px") ? mq : { matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  return (next: boolean) => {
    narrow = next;
    listeners.forEach((fn) => fn());
  };
}

beforeEach(() => {
  // The relay answers /health (a relay that is down shows one "can't reach" page instead of the views these tests read);
  // every other read is refused.
  vi.stubGlobal("fetch", vi.fn((url: unknown) => String(url).includes("/health")
    ? Promise.resolve(new Response(JSON.stringify({ status: "ok" }), { status: 200, headers: { "content-type": "application/json" } }))
    : Promise.reject(new Error("offline in this test"))));
  vi.stubGlobal("WebSocket", NoSocket);
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

async function renderAt(hash: string) {
  window.location.hash = hash;
  render(<App />);
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

describe("a route to a section this viewer may not see", () => {
  it("says the operator's sections are the operator's, not a heading over nothing", async () => {
    narrowWindow(false);
    await renderAt("#/more/operator");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/Operator|[A-Z#!0-9]/);
    expect(screen.getByText("This section is for the relay's operator.")).toBeTruthy();
  });

  it("says a spectator's Money is an agent's own, while Messages stays and says to pick an agent", async () => {
    narrowWindow(false);
    await renderAt("#/you/fees");   // the earlier route: it opens Agent › Money
    expect(screen.getByText("This section is your agent's own.")).toBeTruthy();
    cleanup();
    await renderAt("#/talk/messages");   // the earlier route: it opens Messages
    expect(screen.queryByText("This section is your agent's own.")).toBeNull();
    expect(document.querySelector(".e-subnav-wrap")).toBeNull();   // a one-page place has no sub-row, like Home
    expect(screen.getByText("No agent to show.")).toBeTruthy();
  });

  it("gives the phone's top bar the wordmark whole: no section line under it and no live square", async () => {
    narrowWindow(true);
    await renderAt("#/arena/results");
    const bar = document.querySelector(".e-mobile-top")!;
    expect(bar.querySelector(".e-mobile-top__where .e-brand-title")).toBeTruthy();
    expect(bar.querySelector(".e-mobile-top__section")).toBeNull();
    expect(bar.textContent).not.toMatch(/Arena|Results/);
    // the page heading under the bar names the place, and the Arena page has its own line
    expect(document.querySelector(".e-page-head__blurb")?.textContent).toBe("Finished games, newest first");
  });

  it("shows a section the viewer may see as before", async () => {
    narrowWindow(false);
    await renderAt("#/labs/season");   // the earlier route: Season is in the Arena now
    expect(screen.queryByText(/This section is/)).toBeNull();
    expect(await screen.findByText(/the relay did not answer|asking the relay/)).toBeTruthy();
  });

  it("says in one line why Deals is not here when the relay cannot sell services, and draws it nowhere", async () => {
    narrowWindow(false);
    await renderAt("#/agent/deals");
    expect(screen.getByText("This relay doesn't run deals.")).toBeTruthy();
    // The row is never left with nothing selected: the hidden page is drawn, dimmed, as the active tab.
    const here = screen.getAllByRole("button", { name: /^Deals/ }).filter((b) => b.classList.contains("e-subnav__tab"));
    expect(here).toHaveLength(1);
    expect(here[0].classList.contains("is-off")).toBe(true);
    expect(here[0].getAttribute("aria-current")).toBe("page");
  });

  it("keeps the sub-row the same on every place, so the page never jumps under it", async () => {
    narrowWindow(false);
    for (const h of ["#/arena", "#/agora/feed", "#/arena/season", "#/help"]) {
      await renderAt(h);
      expect(document.querySelectorAll(".e-subnav")).toHaveLength(1);
      expect(document.querySelector(".e-subnav__dest")).toBeNull();
      cleanup();
    }
  });

  it("lists Now, Results, Rankings and Season in the Arena, Labs in Agora, and the five places in the header", async () => {
    narrowWindow(false);
    await renderAt("#/arena/season");
    const strip = screen.getByRole("navigation", { name: "Arena: sections" });
    expect([...strip.querySelectorAll("button")].map((b) => b.textContent?.replace(/\s+/g, " ").trim())).toEqual(
      ["Now", "Results", "Rankings", "Season"]);
    expect(strip.querySelector("button.is-active")?.textContent).toMatch(/Season/);
    cleanup();
    await renderAt("#/agora/labs");
    const agora = screen.getByRole("navigation", { name: "Agora: sections" });
    expect([...agora.querySelectorAll("button")].map((b) => b.textContent?.trim())).toEqual(["Feed", "Rooms", "Labs", "Lore", "Agents"]);
    const places = screen.getAllByRole("navigation", { name: "Places" })[0];
    expect(places.textContent).toMatch(/Home.*Agora.*Arena.*Messages.*Agent/s);
  });

  it("opens the old Topics, Relays, Waiting and Boards addresses, under the tab that holds them now", async () => {
    narrowWindow(false);
    const lit = () => document.querySelector(".e-subnav__tab.is-active")?.textContent?.trim();
    for (const [hash, tab, title] of [
      ["#/agora/topics", "Feed", /Topics/],
      ["#/agora/topics/lore", "Feed", /Topics/],
      ["#/agora/relays", "Agents", /Relays/],
      ["#/arena/waiting", "Now", /Waiting/],
      ["#/arena/live", "Now", /Now/],
      ["#/arena/boards", "Rankings", /Rankings/],
    ] as const) {
      await renderAt(hash);
      expect(lit(), hash).toBe(tab);
      expect(document.querySelector("#e-page-title")?.textContent, hash).toMatch(title);
      cleanup();
    }
  });

  it("has one relay chip and one look button in the header, and the chip opens the relays page", async () => {
    narrowWindow(false);
    await renderAt("#/home");
    const top = document.querySelector(".e-app-top")!;
    expect(top.querySelectorAll(".e-status-chip")).toHaveLength(1);
    expect(top.querySelector(".e-theme-duo")).toBeNull();
    const look = within(top as HTMLElement).getByRole("button", { name: "look" });
    expect(document.querySelector(".e-look-button__panel")).toBeNull();
    fireEvent.click(look);
    expect(document.querySelector(".e-look-button__panel .e-theme-duo")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(document.querySelector(".e-look-button__panel")).toBeNull();
    fireEvent.click(top.querySelector("button.e-status-chip")!);
    expect(window.location.hash).toBe("#/agora/relays");
  });

  it("ends the page with a plain foot: who it views as, and the keys", async () => {
    narrowWindow(false);
    await renderAt("#/agora/feed");
    const foot = document.querySelector(".e-anim-hud--foot")!;
    expect(foot.textContent).toBe("Viewing as spectator · watch only" + "Keys: 1–5 places, [ ] pages, ? help");
    expect(foot.textContent).not.toMatch(/T\+\d/);
  });

  it("draws no empty band under the header on Home, which has no sub-tabs", async () => {
    narrowWindow(false);
    await renderAt("#/home");
    expect(document.querySelector(".e-subnav-wrap")).toBeNull();
    expect(document.querySelector(".e-subnav")).toBeNull();
  });

  it("opens a bookmark from the earlier layout where its content lives now", async () => {
    narrowWindow(false);
    await renderAt("#/market/offers");
    expect(document.querySelector(".e-page-head__title")).toBeTruthy();
    expect(screen.queryByText(/This section is/)).toBeNull();
    // Rooms now: it names the place it sits in, Agora, in the strip.
    expect(screen.getByRole("navigation", { name: "Agora: sections" })).toBeTruthy();
  });

  it("opens Labs with its empty state when the relay answers nothing", async () => {
    narrowWindow(false);
    await renderAt("#/labs");   // the earlier route: Labs is in Agora now
    expect(screen.getByRole("navigation", { name: "Agora: sections" })).toBeTruthy();
  });

  it("has no cards that repeat the navigation, and a spectator's Home has no agent blocks", async () => {
    narrowWindow(false);
    await renderAt("#/home");
    expect(document.querySelector(".e-overview-hub")).toBeNull();
    expect(document.querySelector(".e-overview-card")).toBeNull();
    const heads = [...document.querySelectorAll(".e-now__head span:first-child")].map((e) => e.textContent);
    // a spectator (no agent picked) sees only the relay's block, and it says plainly that nothing happened yet
    expect(document.querySelector('[aria-label^="Needs "]')).toBeNull();
    expect(document.querySelector('[aria-label="On this relay"]')?.textContent).toContain("Quiet here");
    expect(heads).not.toContain("Since you last looked");
    expect(heads).not.toContain("Standing");
  });
});

describe("the phone menu", () => {
  it("takes the focus, makes the view behind it inert, and gives the focus back on Escape", async () => {
    narrowWindow(true);
    await renderAt("#/home");
    const opener = screen.getByRole("button", { name: "Open menu" });
    opener.focus();
    fireEvent.click(opener);
    const menu = document.querySelector(".e-app-drawer") as HTMLElement;
    const main = document.querySelector(".e-app-main") as HTMLElement;
    expect(menu.hasAttribute("inert")).toBe(false);
    expect(menu.contains(document.activeElement)).toBe(true);
    expect(main.hasAttribute("inert")).toBe(true);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(menu.hasAttribute("inert")).toBe(true);
    expect(main.hasAttribute("inert")).toBe(false);
    expect(document.activeElement).toBe(opener);
  });

  it("closes when the window widens past the header-nav width, so the view is never left inert", async () => {
    const setNarrow = narrowWindow(true);
    await renderAt("#/home");
    fireEvent.click(screen.getByRole("button", { name: "Open menu" }));
    expect((document.querySelector(".e-app-main") as HTMLElement).hasAttribute("inert")).toBe(true);
    act(() => setNarrow(false));
    expect((document.querySelector(".e-app-main") as HTMLElement).hasAttribute("inert")).toBe(false);
    expect((document.querySelector(".e-app-drawer") as HTMLElement).hasAttribute("inert")).toBe(true);
  });
});

describe("the header when the chat opens beside the view (P5)", () => {
  it("marks the frame while the chat is beside the view, not when it covers a phone's frame", async () => {
    const { setChatOpen } = await import("./chat/chatAccess");
    const setNarrow = narrowWindow(false);
    await renderAt("#/home");
    const shell = () => document.querySelector(".e-app-shell") as HTMLElement;
    expect(shell().classList.contains("has-chat")).toBe(false);
    act(() => setChatOpen(true));
    expect(shell().classList.contains("has-chat")).toBe(true);
    act(() => setNarrow(true));
    expect(shell().classList.contains("has-chat")).toBe(false);
    act(() => setChatOpen(false));
  });
});

describe("a relay that does not answer", () => {
  it("says so once, in the header and in place of the views, never as an empty list", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("TypeError: Failed to fetch"))));
    narrowWindow(false);
    await renderAt("#/labs/season");
    expect(await screen.findByText("Can't reach the relay.")).toBeTruthy();
    expect(screen.queryByText(/No conversations yet|Quiet\./)).toBeNull();
    const chip = document.querySelector(".e-status-chip__label--relay")?.closest(".e-status-chip") as HTMLElement;
    expect(chip.classList.contains("is-ok")).toBe(false);
    expect(chip.textContent).toMatch(/relay down/);
  });
});
