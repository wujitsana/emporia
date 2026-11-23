// @vitest-environment jsdom
/** The now-strip is a row only while the viewed agent is in a game: idle, nothing is drawn. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Session } from "../api";

const sessions: { current: Partial<Session>[] } = { current: [] };

vi.mock("../relayEnv", async (orig) => ({ ...(await orig<typeof import("../relayEnv")>()), VIEWER_ID: "alpha" }));
vi.mock("../api", async (orig) => {
  const m = await orig<typeof import("../api")>();
  return { ...m, api: { ...m.api, agentSessions: () => Promise.resolve({ sessions: sessions.current }) } };
});

afterEach(cleanup);

const game = { session_id: "s1", module_type: "blotto", status: "active", participants: ["alpha", "beta"], step_number: 2 };

async function strip() {
  const { NowStrip } = await import("./NowStrip");
  const out = render(<NowStrip navigate={() => {}} />);
  await new Promise((r) => setTimeout(r, 0));
  return out.container;
}

describe("NowStrip", () => {
  it("draws no row when the agent is not in a game", async () => {
    sessions.current = [];
    const c = await strip();
    expect(c.querySelector(".e-now-strip")).toBeNull();
    expect(screen.queryByText(/is not in a game/)).toBeNull();
  });

  it("draws the line while the agent is in a game", async () => {
    sessions.current = [game];
    const c = await strip();
    expect(c.querySelector(".e-now-strip")?.textContent).toMatch(/alpha: .*against beta/);
  });
});
