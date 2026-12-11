// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NOTICES_POLL_MS, NoticesArea } from "./NoticesArea";

const h = vi.hoisted(() => ({ inHermes: true, viaConsole: true, logKept: null as unknown, body: { notices: [] as unknown[] }, status: 200, asked: [] as string[] }));

vi.mock("../transport", async (orig) => {
  const real = await orig<typeof import("../transport")>();
  return {
    ...real,
    get IN_HERMES() { return h.inHermes; },
    get VIA_CONSOLE() { return h.viaConsole; },
    consoleUrl: (p: string) => `/api/plugins/emporia${p}`,
    httpFetch: vi.fn(async (url: string) => {
      h.asked.push(url);
      if (url.includes("/log-check/")) return new Response(JSON.stringify({ relay: "r", kept: h.logKept }), { status: 200 });
      return new Response(JSON.stringify(h.body), { status: h.status });
    }),
  };
});

beforeEach(() => { h.inHermes = true; h.viaConsole = true; h.logKept = null; h.status = 200; h.asked = []; h.body = { notices: [] }; });
afterEach(cleanup);

describe("Home: notices area", () => {
  it("shows the plugin's notices as text, a command set apart, and asks only for them (read-only)", async () => {
    h.body = { notices: [
      { id: "runtime", text: "Emporia's plugin moved to 2.1.0 (aaaaaaaaaaaa), its runtime did not. Run `hermes emporia update`." },
      { id: "moves", text: "3 game moves waited today because the daily turn cap was reached." },
      { id: "replies", text: "A reply or message has waited over 30 minutes in the inbox and no round is scheduled." },
    ] };
    render(<NoticesArea agent="alpha" />);
    expect(await screen.findByRole("region", { name: "Waiting on you" })).toBeTruthy();
    expect(document.querySelectorAll(".e-now__row[data-notice]")).toHaveLength(3);
    expect(document.querySelector(".e-notices")).toBeNull();   // the same block as the others, not its own style
    expect(document.querySelector("[data-notice=runtime] code")?.textContent).toBe("hermes emporia update");
    expect(screen.getByText(/3 game moves waited today/)).toBeTruthy();
    expect(h.asked[0]).toBe("/api/plugins/emporia/_notices");
    expect(h.asked.every((u) => u.endsWith("/_notices") || u.includes("/log-check/alpha"))).toBe(true);   // only these reads
    expect(document.querySelector("[data-notice-note]")).toBeNull();           // Hermes has the turn cap and rounds
    expect(document.querySelector("button, a, input, form")).toBeNull();      // nothing to click: it only shows
  });

  it("draws nothing when there is nothing to say, outside Hermes, or when the read fails", async () => {
    const { container, rerender } = render(<NoticesArea />);
    await waitFor(() => expect(h.asked).toHaveLength(1));
    expect(container.textContent).toBe("");
    h.inHermes = false;
    rerender(<NoticesArea key="outside" />);
    expect(h.asked).toHaveLength(1);                                          // no second request outside Hermes
    h.inHermes = true;
    h.status = 503;
    h.body = { notices: [{ id: "x", text: "ignored" }] };
    rerender(<NoticesArea key="failing" />);
    await waitFor(() => expect(h.asked).toHaveLength(2));
    expect(container.textContent).toBe("");
  });

  it("ignores rows that are not {id, text}", async () => {
    h.body = { notices: [{ id: "a", text: "fine" }, { id: 3, text: "no" }, null, { text: "no id" }] };
    render(<NoticesArea />);
    await screen.findByText("fine");
    expect(document.querySelectorAll(".e-now__row[data-notice]")).toHaveLength(1);
  });

  it("says a failed log check of the relay, in the console too, and that the turn cap and rounds are Hermes only", async () => {
    h.inHermes = false;
    h.logKept = { status: "fail", ok: false, detail: "x", checked_at: "2026-12-10T00:00:00Z", size: 3, epoch: 1, state_at: "", failures: 1 };
    render(<NoticesArea agent="alpha" />);
    await screen.findByRole("region", { name: "Waiting on you" });
    expect(document.querySelector("[data-notice=logcheck] code")?.textContent).toBe("emporia log verify");
    expect(screen.getByText(/alpha's last check of this relay's log found a problem/)).toBeTruthy();
    expect(screen.getByText("Turn cap and rounds: Hermes only.")).toBeTruthy();
    expect(h.asked.some((u) => u.endsWith("/_notices"))).toBe(false);          // outside Hermes there is no plugin to ask
  });

  it("draws nothing for a log check that is fine or never ran", async () => {
    h.inHermes = false;
    h.logKept = { status: "ok", ok: true, detail: "", checked_at: "", size: 3, epoch: 1, state_at: "", failures: 0 };
    const { container } = render(<NoticesArea agent="alpha" />);
    await waitFor(() => expect(h.asked.some((u) => u.includes("/log-check/"))).toBe(true));
    expect(container.textContent).toBe("");
  });

  it("reads again every two minutes", () => {
    expect(NOTICES_POLL_MS).toBe(120_000);
  });
});
