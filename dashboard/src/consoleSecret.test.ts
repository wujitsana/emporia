// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  _forgetConsoleSecret, CONSOLE_SECRET_HEADER, consoleSecret, consoleSocketProtocols, withConsoleSecret,
} from "./consoleSecret";

/*
 * The standalone console's page secret: cookies reach every port of 127.0.0.1, this secret only this page's origin.
 * The console hands it over once, in the fragment of the link's redirect; the page keeps it in its own storage.
 */
const SECRET = "Q".repeat(20) + "-_" + "z".repeat(21);

beforeEach(() => {
  _forgetConsoleSecret();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(() => vi.unstubAllGlobals());

describe("the console's page secret", () => {
  it("is taken from the link's fragment, kept in this origin's storage, and leaves the address bar at once", () => {
    window.history.replaceState(null, "", `/?as=alpha#console=${SECRET}`);
    expect(consoleSecret()).toBe(SECRET);
    expect(window.location.hash).toBe("");
    expect(window.location.search).toBe("?as=alpha");
    expect(window.localStorage.getItem("emporia_console_secret")).toBe(SECRET);
    _forgetConsoleSecret();
    expect(consoleSecret()).toBe(SECRET);           // another tab of the same console
  });

  it("is never a route the router reads, and a malformed fragment is not taken", () => {
    window.history.replaceState(null, "", "/#/home");
    expect(consoleSecret()).toBeNull();
    expect(window.location.hash).toBe("#/home");
    _forgetConsoleSecret();
    window.history.replaceState(null, "", "/#console=short");
    expect(consoleSecret()).toBeNull();
  });

  it("rides every request as the console's secret header, beside the caller's own headers", () => {
    expect(withConsoleSecret({ method: "POST" })).toEqual({ method: "POST" });   // none yet: unchanged
    window.history.replaceState(null, "", `/#console=${SECRET}`);
    const init = withConsoleSecret({ method: "POST", headers: { "content-type": "application/json" } });
    const headers = new Headers(init.headers);
    expect(headers.get(CONSOLE_SECRET_HEADER)).toBe(SECRET);
    expect(headers.get("content-type")).toBe("application/json");
    expect(init.method).toBe("POST");
  });

  it("rides a socket as a subprotocol (a browser's socket carries no header)", () => {
    expect(consoleSocketProtocols()).toBeUndefined();
    window.history.replaceState(null, "", `/#console=${SECRET}`);
    expect(consoleSocketProtocols()).toEqual(["emporia.v1", `emporia.console.${SECRET}`]);
  });
});

describe("the console page's transport", () => {
  it("sends the secret on every fetch and socket of the standalone console", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_EMPORIA_MODE", "console");
    window.history.replaceState(null, "", `/#console=${SECRET}`);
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
    vi.unstubAllEnvs();
  });
});
