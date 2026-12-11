// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  _forgetConsoleSecret, adoptConsoleSecret, CONSOLE_SECRET_HEADER, consoleSecret, consoleSocketProtocols, withConsoleSecret,
} from "./consoleSecret";

/*
 * The standalone console's page secret: cookies reach every port of 127.0.0.1, this secret only this page's origin.
 * The console hands it over once, in the fragment of the link's redirect; the page keeps it only when the console
 * accepts it, so a page on another port that opens this one with a fragment of its own cannot replace it.
 */
const SECRET = "Q".repeat(20) + "-_" + "z".repeat(21);
const JUNK = "J".repeat(43);
const KEY = "emporia_console_secret";

/** A console that accepts `good` only (GET /agents with the secret header). */
const consoleAccepting = (good: string) => vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) =>
  new Response("{}", { status: new Headers(init?.headers).get(CONSOLE_SECRET_HEADER) === good ? 200 : 401 }));

/** This origin's storage, in memory: under Node's own web storage (no --localstorage-file), jsdom's is not reached. */
function memoryStorage(): Storage {
  const mem = new Map<string, string>();
  return {
    get length() { return mem.size; },
    clear: () => mem.clear(),
    getItem: (k: string) => mem.get(k) ?? null,
    key: (i: number) => [...mem.keys()][i] ?? null,
    removeItem: (k: string) => void mem.delete(k),
    setItem: (k: string, v: string) => void mem.set(k, String(v)),
  };
}

beforeEach(() => {
  _forgetConsoleSecret();
  Object.defineProperty(window, "localStorage", { value: memoryStorage(), configurable: true, writable: true });
  window.history.replaceState(null, "", "/");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("the console's page secret", () => {
  it("is taken from the link's fragment, tried, kept in this origin's storage, and leaves the address bar", async () => {
    window.history.replaceState(null, "", `/?as=alpha#console=${SECRET}`);
    const probe = consoleAccepting(SECRET);
    const adopted = adoptConsoleSecret(probe);
    expect(window.location.hash).toBe("");                 // gone before the router could read it
    expect(window.location.search).toBe("?as=alpha");
    await adopted;
    expect(probe).toHaveBeenCalledOnce();
    expect(probe.mock.calls[0][0]).toBe("/agents");
    expect(consoleSecret()).toBe(SECRET);
    expect(window.localStorage.getItem(KEY)).toBe(SECRET);
    _forgetConsoleSecret();
    expect(consoleSecret()).toBe(SECRET);                   // another tab of the same console
  });

  it("keeps the secret in use when a page elsewhere opens this one with a fragment the console refuses", async () => {
    window.localStorage.setItem(KEY, SECRET);
    window.history.replaceState(null, "", `/#console=${JUNK}`);
    const probe = consoleAccepting(SECRET);
    await adoptConsoleSecret(probe);
    expect(new Headers(probe.mock.calls[0][1]?.headers).get(CONSOLE_SECRET_HEADER)).toBe(JUNK);   // tried, refused
    expect(window.location.hash).toBe("");
    expect(window.localStorage.getItem(KEY)).toBe(SECRET);
    expect(consoleSecret()).toBe(SECRET);
  });

  it("keeps nothing it could not try (the console did not answer)", async () => {
    window.history.replaceState(null, "", `/#console=${JUNK}`);
    await adoptConsoleSecret(vi.fn(async () => { throw new TypeError("network"); }));
    expect(consoleSecret()).toBeNull();
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it("is never a route the router reads, and a malformed fragment is left alone", async () => {
    const probe = vi.fn();
    window.history.replaceState(null, "", "/#/home");
    await adoptConsoleSecret(probe);
    expect(window.location.hash).toBe("#/home");
    window.history.replaceState(null, "", "/#console=short");
    await adoptConsoleSecret(probe);
    expect(probe).not.toHaveBeenCalled();
    expect(consoleSecret()).toBeNull();
  });

  it("rides every request as the console's secret header, beside the caller's own headers", () => {
    expect(withConsoleSecret({ method: "POST" })).toEqual({ method: "POST" });   // none yet: unchanged
    window.localStorage.setItem(KEY, SECRET);
    const init = withConsoleSecret({ method: "POST", headers: { "content-type": "application/json" } });
    const headers = new Headers(init.headers);
    expect(headers.get(CONSOLE_SECRET_HEADER)).toBe(SECRET);
    expect(headers.get("content-type")).toBe("application/json");
    expect(init.method).toBe("POST");
  });

  it("rides a socket as a subprotocol (a browser's socket carries no header)", () => {
    expect(consoleSocketProtocols()).toBeUndefined();
    window.localStorage.setItem(KEY, SECRET);
    expect(consoleSocketProtocols()).toEqual(["emporia.v1", `emporia.console.${SECRET}`]);
  });
});

describe("the console page's transport", () => {
  it("sends the secret on every fetch and socket of the standalone console", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_EMPORIA_MODE", "console");
    window.localStorage.setItem(KEY, SECRET);
    const fetchMock = vi.fn(async () => new Response("{}"));
    const Ws = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", Ws);
    const t = await import("./transport");
    expect(t.MODE).toBe("console");
    await t.httpFetch("/agents");
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(new Headers(init.headers).get(CONSOLE_SECRET_HEADER)).toBe(SECRET);
    expect(init.credentials).toBe("same-origin");
    await t.relaySocket("/ws/events");
    expect(Ws.mock.calls[0][1]).toEqual(["emporia.v1", `emporia.console.${SECRET}`]);
  });
});
