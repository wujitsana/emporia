// @vitest-environment jsdom
/**
 * The Hermes tab across a profile switch: Hermes drops the old profile's bundle, loads the new
 * profile's (a fresh script run, tagged data-hermes-profile) and mounts its registered component
 * on a new element. The new tab must draw the new profile's app without a browser refresh.
 */
import { act, cleanup, render } from "@testing-library/react";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class NoSocket {
  static OPEN = 1;
  readyState = 3;
  onclose: (() => void) | null = null;
  constructor() { setTimeout(() => this.onclose?.(), 0); }
  send() {}
  close() {}
}

const roots: ShadowRoot[] = [];
const realAttach = Element.prototype.attachShadow;

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

/** Runs the bundle the way Hermes does for one profile and returns the component it registers. */
async function loadBundle(profile: string, authedFetch?: (url: string) => Promise<Response>): Promise<React.ComponentType> {
  vi.resetModules();
  const script = document.createElement("script");
  script.setAttribute("data-hermes-profile", profile);
  script.setAttribute("src", `http://localhost/dashboard-plugins/@${profile}/emporia/dist/index.js`);
  Object.defineProperty(document, "currentScript", { value: script, configurable: true });
  let registered: React.ComponentType | null = null;
  const w = window as unknown as Record<string, unknown>;
  w.__HERMES_PLUGIN_SDK__ = {
    React,
    hooks: { useRef: React.useRef, useEffect: React.useEffect },
    authedFetch: authedFetch ?? ((url: string) => String(url).endsWith("/agents") ? json({ agents: ["alpha", "beta"], sockets: false }) : json({})),
    buildWsUrl: async () => "ws://x",
  };
  w.__HERMES_PLUGINS__ = { register: (_n: string, c: unknown) => { registered = c as React.ComponentType; } };
  await import("./hermesPlugin");
  Object.defineProperty(document, "currentScript", { value: null, configurable: true });
  if (!registered) throw new Error("bundle did not register");
  return registered;
}

/** Waits until the screen before the app has given way (or, with `until`, until that text shows). */
async function settle(until?: string) {
  const done = () => {
    const root = roots.at(-1);
    const text = (root?.textContent ?? "").trim();
    if (until) return text.includes(until);
    return !!text && !root!.querySelector("[data-emporia-screen]");
  };
  for (let i = 0; i < 600 && !done(); i++) await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
}

beforeEach(() => {
  roots.length = 0;
  Element.prototype.attachShadow = function (init: ShadowRootInit) {
    const r = realAttach.call(this, { ...init, mode: "open" });
    roots.push(r);
    return r;
  };
  vi.stubGlobal("fetch", vi.fn((url: unknown) => String(url).includes("style.css")
    ? Promise.resolve(new Response("", { status: 200 }))
    : String(url).includes("/health") ? json({ status: "ok" }) : Promise.reject(new Error("offline"))));
  vi.stubGlobal("WebSocket", NoSocket);
  Element.prototype.scrollIntoView = () => {};
  window.matchMedia = (() => ({ matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  Element.prototype.attachShadow = realAttach;
  vi.unstubAllGlobals();
});

describe("the Hermes tab", () => {
  it("draws the app, and again for the next profile after a switch (no refresh)", async () => {
    const A = await loadBundle("alpha");
    const first = render(React.createElement(A));
    await settle();
    expect(roots.at(-1)!.textContent!.length, "alpha's tab is blank").toBeGreaterThan(20);
    first.unmount();

    const B = await loadBundle("beta");
    render(React.createElement(B));
    await settle();
    const text = roots.at(-1)!.textContent ?? "";
    expect(text.length, "beta's tab is blank after the switch").toBeGreaterThan(20);
    expect((window as unknown as { __EMPORIA_HERMES_PROFILE__?: { name: string } }).__EMPORIA_HERMES_PROFILE__?.name).toBe("beta");
  }, 60_000);

  it("reads nothing from Hermes's address and writes nothing to it: the profile is the tag's, the agent a label", async () => {
    window.history.replaceState({ host: "state" }, "", "/emporia?profile=alpha&as=alpha&capture=1#/arena/games/s-9");
    const here = window.location.href;
    const push = vi.spyOn(window.history, "pushState");
    const replace = vi.spyOn(window.history, "replaceState");
    const dispatched = vi.spyOn(window, "dispatchEvent");
    try {
      const B = await loadBundle("beta");
      render(React.createElement(B));
      await settle();
      await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
      const root = roots.at(-1)!;
      expect((window as unknown as { __EMPORIA_HERMES_PROFILE__?: { name: string } }).__EMPORIA_HERMES_PROFILE__?.name).toBe("beta");
      // The agent is named; switching the profile is Hermes's own picker's (the tab's SDK has no call for it).
      const as = root.querySelector(".e-viewer-switch");
      expect(as?.tagName).toBe("SPAN");
      expect(as?.textContent).toContain("beta");
      expect(root.querySelector("select[aria-label='Agent'], select[aria-label='View as agent']")).toBeNull();
      // Moving through the app is the app's own state.
      const route = await import("./dashboardRoute");
      expect(route.currentHash().startsWith("#/arena/games/s-9")).toBe(false);
      await act(async () => { route.goToHash("#/agora/feed"); });
      expect(route.routeFromHash().view).toBe("stoa");
      expect(push).not.toHaveBeenCalled();
      expect(replace).not.toHaveBeenCalled();
      expect(dispatched.mock.calls.map(([e]) => e.type).filter((t) => t === "popstate" || t === "hashchange")).toEqual([]);
      expect(window.location.href).toBe(here);
      expect(window.history.state).toEqual({ host: "state" });
    } finally {
      vi.restoreAllMocks();
      window.history.replaceState(null, "", "/");
    }
  }, 60_000);

  it("a tab dropped while it was still starting leaves nothing behind for the next profile", async () => {
    const A = await loadBundle("alpha");
    render(React.createElement(A)).unmount();   // Hermes switched before alpha's tab finished mounting
    const B = await loadBundle("beta");
    render(React.createElement(B));
    await settle();
    await act(async () => { await new Promise((r) => setTimeout(r, 300)); });   // alpha's late steps would land now
    expect(roots.at(-1)!.textContent!.length, "beta's tab is blank").toBeGreaterThan(20);
    expect((window as unknown as { __EMPORIA_HERMES_PROFILE__?: { name: string } }).__EMPORIA_HERMES_PROFILE__?.name).toBe("beta");
  }, 60_000);

  it("says in a profile it is not set up in what Emporia is and which command to run", async () => {
    const Tab = await loadBundle("default", () => json({ setup_needed: true }, 503));
    render(React.createElement(Tab));
    await settle("not set up");
    const text = roots.at(-1)!.textContent!;
    expect(text).toContain("Emporia is not set up in this profile");
    expect(text).toContain("\nhermes emporia setup\n");
    expect(text).toContain("hermes -p NAME dashboard");
  }, 60_000);

  it("says why it could not start, and starts on another try", async () => {
    let broken = true;
    const Tab = await loadBundle("beta", (url) => {
      if (broken) throw new Error("no SDK here");
      return String(url).endsWith("/agents") ? json({ agents: ["beta"], sockets: false }) : json({});
    });
    render(React.createElement(Tab));
    await settle("no SDK here");
    broken = false;
    await act(async () => { roots.at(-1)!.querySelector<HTMLButtonElement>('[data-emporia-action="retry"]')!.click(); });
    await settle();
    expect(roots.at(-1)!.querySelector(".e-viewer-switch")?.textContent).toContain("beta");
  }, 60_000);
});
