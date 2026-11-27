// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import fixture from "../fixtures/loreBook.json";
import { SPILLWAY } from "../arenaFixtures";
import type { LoreBook } from "../loreBook";
import { _clearSessionRecords } from "../sessionRecord";
import { stepWindow } from "./stepWindow";
import { WatchRoute } from "./WatchRoute";

const book = structuredClone(fixture.book) as unknown as LoreBook;
const sid = SPILLWAY.session.session_id;
let health: unknown = {};
const calls: { url: string; method: string }[] = [];
const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

beforeEach(() => {
  _clearSessionRecords();
  health = {};
  calls.length = 0;
  window.location.hash = "#/watch/x";
  fetchMock.mockReset();
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, method: init?.method ?? "GET" });
    if (u.endsWith(`/sessions/${sid}/actions`)) return reply({ session_id: sid, actions: SPILLWAY.actions });
    if (u.endsWith(`/sessions/${sid}/chat`)) {
      return reply({ session_id: sid, chat_enabled: true, messages: [
        { message_id: "m1", agent_id: "beta", content: "Channel 1 is mine.", created_at: "2026-11-13T12:03:00Z", step: 4 },
        { message_id: "m2", agent_id: "alpha", content: JSON.stringify({ v: 1, enc: "x25519" }), created_at: "2026-11-13T12:04:00Z", step: 4 },
      ] });
    }
    if (u.endsWith(`/sessions/${sid}`)) return reply(SPILLWAY.session);
    if (u.endsWith("/health")) return reply(health);
    if (u.includes("/lore/book")) return reply(book);
    return reply({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const game = (step: number | null, around: number | null = null) => <WatchRoute route={{ kind: "game", sessionId: sid, step, around }} />;
const nTicks = () => document.querySelectorAll("[data-tick]").length;

describe("stepWindow", () => {
  it("is the whole game, or the steps either side of one, kept inside the log", () => {
    expect(stepWindow(12, null, null)).toEqual({ lo: 0, hi: 11 });
    expect(stepWindow(12, 11, 2)).toEqual({ lo: 9, hi: 11 });
    expect(stepWindow(12, 1, 3)).toEqual({ lo: 0, hi: 4 });
    expect(stepWindow(12, 99, 2)).toEqual({ lo: 9, hi: 11 });
    expect(stepWindow(12, null, 2)).toEqual({ lo: 0, hi: 11 });
  });
});

describe("the watch card for a game", () => {
  it("opens at the step the address names: the board, the move, the quote said at it, the ticks and the footer", async () => {
    const last = SPILLWAY.actions.length;
    render(game(4));
    await waitFor(() => expect(document.querySelector("[data-testid=spillway-svg]")).toBeTruthy());
    expect(screen.getByRole("heading", { name: /spillway/i })).toBeTruthy();
    expect(screen.getByText(`move 4 / ${last}`)).toBeTruthy();
    expect(nTicks()).toBe(last + 1);
    await waitFor(() => expect(screen.getByText(/beta: “Channel 1 is mine\.”/)).toBeTruthy());
    // a sealed line is never drawn
    expect(document.body.textContent).not.toContain("x25519");
    expect(screen.getByText("live relay · from the public record")).toBeTruthy();
  });

  it("ends on the final step with the verdict when no step is named; the arrows step; Esc goes to the game's page", async () => {
    const last = SPILLWAY.actions.length;
    render(game(null));
    await waitFor(() => expect(screen.getByText(`move ${last} / ${last}`)).toBeTruthy());
    expect(document.querySelector("[data-testid=win-line]")).toBeTruthy();
    act(() => { fireEvent.keyDown(window, { key: "ArrowLeft" }); });
    expect(screen.getByText(`move ${last - 1} / ${last}`)).toBeTruthy();
    act(() => { fireEvent.keyDown(window, { key: "Escape" }); });
    expect(window.location.hash).toBe(`#/arena/games/${sid}`);
  });

  it("plays only the steps around the named one", async () => {
    render(game(4, 1));
    await waitFor(() => expect(document.querySelector("[data-testid=spillway-svg]")).toBeTruthy());
    await waitFor(() => expect(nTicks()).toBe(3));                    // under a loaded run the steps render after the board
    await waitFor(() => expect(screen.getByText(`move 4 / ${SPILLWAY.actions.length}`)).toBeTruthy());
    act(() => { fireEvent.keyDown(window, { key: "ArrowRight" }); });
    act(() => { fireEvent.keyDown(window, { key: "ArrowRight" }); });
    await waitFor(() => expect(screen.getByText(`move 5 / ${SPILLWAY.actions.length}`)).toBeTruthy());
  });

  it("says so when the game cannot be read", async () => {
    fetchMock.mockImplementation(() => reply({}, 404));
    render(game(null));
    await waitFor(() => expect(screen.getByText("This game could not be read.")).toBeTruthy());
  });

  it("has no button, and nothing of the viewer or the settings in it", async () => {
    render(game(4));
    await waitFor(() => expect(document.querySelector("[data-testid=spillway-svg]")).toBeTruthy());
    expect(document.querySelector("button, input, select, textarea")).toBeNull();
    const text = document.body.textContent ?? "";
    for (const word of ["Settings", "viewer", "key", "token", "Agent"]) expect(text.toLowerCase()).not.toContain(word.toLowerCase());
  });

  it("is visibility only: every request is a GET and no socket is opened", async () => {
    const ws = vi.fn();
    vi.stubGlobal("WebSocket", ws);
    render(game(4));
    await waitFor(() => expect(document.querySelector("[data-testid=spillway-svg]")).toBeTruthy());
    cleanup();
    render(<WatchRoute route={{ kind: "lore", id: book.chapters[0].id }} />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /the lore/i })).toBeTruthy());
    expect(calls.length).toBeGreaterThan(2);
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
    expect(ws).not.toHaveBeenCalled();
  });
});

describe("the footer words", () => {
  it("says testnet only when the relay's own /health says its money is on a test network (the header chip's source)", async () => {
    health = { status: "ok", service: "emporia", version: "1", modules: [], session_count: 0, x402_enabled: true, x402_networks: ["eip155:84532"] };
    render(game(4));
    await waitFor(() => expect(screen.getByText("live relay · testnet · from the public record")).toBeTruthy());
    expect(calls.some((c) => c.url.endsWith("/health") && c.method === "GET")).toBe(true);
  });
  it("leaves the word out when the relay does not say, and says real money when it does", async () => {
    render(game(4));
    await waitFor(() => expect(document.querySelector("[data-testid=spillway-svg]")).toBeTruthy());
    expect(screen.getByText("live relay · from the public record")).toBeTruthy();
    cleanup();
    health = { status: "ok", service: "emporia", version: "1", modules: [], session_count: 0, live_money: ["escrow on a mainnet"] };
    render(game(4));
    await waitFor(() => expect(screen.getByText("live relay · real money · from the public record")).toBeTruthy());
  });
  it("draws the step ticks as plain bars, not a list (no list markers to show)", async () => {
    render(game(4));
    await waitFor(() => expect(document.querySelector("[data-tick]")).toBeTruthy());
    expect(document.querySelector("ol, ul li, li[data-tick]")).toBeNull();
    expect(document.querySelector("[data-tick]")?.tagName).not.toBe("LI");
  });
});

describe("the watch card for a Lore page", () => {
  it("draws the passage and, below it, the plates of the cited games", async () => {
    const withGame = structuredClone(book);
    withGame.chapters[0].canon!.cites = [{ ref: `session:${sid}`, line: "spillway: alpha v beta, alpha won" }];
    fetchMock.mockImplementation((u: string) => {
      const s = String(u);
      calls.push({ url: s, method: "GET" });
      if (s.endsWith(`/sessions/${sid}/actions`)) return reply({ session_id: sid, actions: SPILLWAY.actions });
      if (s.endsWith(`/sessions/${sid}`)) return reply(SPILLWAY.session);
      return reply(withGame);
    });
    render(<WatchRoute route={{ kind: "lore", id: withGame.chapters[0].id }} />);
    await waitFor(() => expect(screen.getByText(withGame.chapters[0].canon!.text)).toBeTruthy());
    await waitFor(() => expect(document.querySelector("[data-plate=game] [data-testid=spillway-svg]")).toBeTruthy());
    expect(screen.getByText(/told by .* · picked by the jury/)).toBeTruthy();
    expect(screen.getByText("every plate is drawn from the cited record")).toBeTruthy();
    expect(document.querySelector("button")).toBeNull();
  });

  it("says so when the page is not in the Lore", async () => {
    render(<WatchRoute route={{ kind: "lore", id: "nope" }} />);
    await waitFor(() => expect(screen.getByText("This page is not in the Lore.")).toBeTruthy());
  });
});
