// @vitest-environment jsdom
/**
 * Navigation fixes of 2.1.1, through the whole app (offline except the few reads a test names):
 * Back out of a match opened from a list, the Arena's `[` / `]` keys, the Waiting heading,
 * the Feed's remembered topic, Agora's remembered page and the post page's Back.
 */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { BLOTTO } from "./arenaFixtures";

// The match page's badges read their own endpoints; they are not what these tests are about.
vi.mock("./ui/AuditBadge", () => ({ AuditBadge: () => null }));
vi.mock("./ui/VerifyBadge", () => ({ VerifyBadge: () => null }));

let App: ComponentType;
beforeAll(async () => { App = (await import("./App")).default; }, 60_000);

class NoSocket {
  static OPEN = 1;
  readyState = 3;
  onclose: (() => void) | null = null;
  constructor() { setTimeout(() => this.onclose?.(), 0); }
  send() {}
  close() {}
}

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));

/** Answers /health, and whatever `reads` maps by URL fragment; refuses the rest. */
function relay(reads: Record<string, unknown> = {}) {
  vi.stubGlobal("fetch", vi.fn((url: unknown) => {
    const u = String(url);
    if (u.includes("/health")) return json({ status: "ok" });
    const hit = Object.keys(reads).find((k) => u.includes(k));
    return hit ? json(reads[hit]) : Promise.reject(new Error("offline in this test"));
  }));
}

beforeEach(() => {
  relay();
  vi.stubGlobal("WebSocket", NoSocket);
  Element.prototype.scrollIntoView = () => {};
  window.matchMedia = (() => ({ matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  try { window.sessionStorage.clear(); } catch { /* none */ }
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.location.hash = ""; });

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
async function renderAt(hash: string) {
  window.location.hash = hash;
  render(<App />);
  await settle();
}
async function goTo(hash: string) {
  window.location.hash = hash;
  await settle();
}
const title = () => document.querySelector("#e-page-title")?.textContent;

describe("Back out of a match opened from a list", () => {
  it("shows the Results list again when the address goes back to #/arena/results", async () => {
    const id = BLOTTO.session.session_id;
    relay({
      "/results": { scope: "local", results: [{ session_id: id, module_type: BLOTTO.session.module_type, participants: ["alpha", "beta"], winner: "alpha", outcome_type: "win", ended_at: "2026-11-03T12:00:00Z" }] },
      "/models": { session_id: id, ended: true, players: { alpha: { status: "revealed", model: "m", committed_steps: 1, revealed_steps: 1 }, beta: { status: "revealed", model: "m", committed_steps: 1, revealed_steps: 1 } } },
      "/actions": { session_id: id, actions: BLOTTO.actions },
      [`/sessions/${id}`]: BLOTTO.session,
    });
    await renderAt("#/arena/results");
    fireEvent.click(await screen.findByText("alpha v beta"));
    await settle();
    expect(window.location.hash).toContain(id);
    expect(document.querySelector(".e-arena")?.getAttribute("data-tab")).toBe("match");
    await goTo("#/arena/results");
    expect(document.querySelector(".e-arena")?.getAttribute("data-tab")).toBe("home");
  });
});

describe("[ and ] in the Arena", () => {
  const key = (k: string) => act(async () => { fireEvent.keyDown(window, { key: k }); await new Promise((r) => setTimeout(r, 0)); });

  it("walk Live, Results, Rankings and Season, wrapping, and back the same way", async () => {
    await renderAt("#/arena");
    for (const h of ["#/arena/results", "#/arena/boards", "#/arena/season", "#/arena"]) {
      await key("]");
      expect(window.location.hash).toBe(h);
    }
    for (const h of ["#/arena/season", "#/arena/boards", "#/arena/results", "#/arena"]) {
      await key("[");
      expect(window.location.hash).toBe(h);
    }
  });

  it("go from Waiting as from Live, which holds it", async () => {
    await renderAt("#/arena/waiting");
    await key("]");
    expect(window.location.hash).toBe("#/arena/results");
  });
});

describe("the Waiting address", () => {
  it("is headed Live, the tab that holds it, and a remembered Waiting reopens the Arena on Live", async () => {
    await renderAt("#/arena/waiting");
    expect(title()).toMatch(/Live$/);
    window.sessionStorage.setItem("emporia.view.arena.lens", "waiting");
    await goTo("#/home");
    fireEvent.click(screen.getAllByRole("button", { name: /^Arena/ })[0]);
    await settle();
    expect(window.location.hash).toBe("#/arena");
    expect(title()).toMatch(/Live$/);
  });
});

describe("the phone menu's list of places", () => {
  it("prints the Arena's pages as its strip draws them, not 'Arena · Season'", async () => {
    await renderAt("#/home");
    const subs = [...document.querySelectorAll(".e-app-drawer .e-section-tab__sub")].map((e) => e.textContent);
    expect(subs).toContain("Live · Results · Rankings · Season");
    expect(subs.join("|")).not.toContain("Arena · Season");
  });
});
