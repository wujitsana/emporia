// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Recent } from "./ArenaView";
import { api } from "../api";

// Results is one read of 12 games. "show more" asks for the relay's larger page; it is not offered when the
// first read already held every game.

const game = (i: number) => ({ session_id: `s${i}`, module_type: "emporia:blotto:v2", participants: ["alpha", "beta"], winner: "alpha",
  outcome_type: "win", termination: "timeout", ended_at: "2026-11-05T13:00:00Z" });
const games = (n: number) => Array.from({ length: n }, (_, i) => game(i)) as never[];

vi.mock("../api", () => ({ api: { results: vi.fn() } }));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));

afterEach(() => { cleanup(); vi.mocked(api.results).mockReset(); });

describe("Results: show more", () => {
  it("raises the limit to 100 on a click, and the button goes once everything is shown", async () => {
    vi.mocked(api.results).mockImplementation((_m, limit = 15) => Promise.resolve({ scope: "this_relay", results: games(Math.min(limit, 31)) }));
    render(<Recent onOpen={() => {}} refreshTrigger={0} more />);
    const button = await screen.findByRole("button", { name: "show more" });
    expect(vi.mocked(api.results)).toHaveBeenLastCalledWith(undefined, 12);
    fireEvent.click(button);
    await waitFor(() => expect(vi.mocked(api.results)).toHaveBeenLastCalledWith(undefined, 100));
    await waitFor(() => expect(screen.queryByRole("button", { name: "show more" })).toBeNull());
  });

  it("offers nothing when the first read held every game, or on the short list", async () => {
    vi.mocked(api.results).mockResolvedValue({ scope: "this_relay", results: games(5) });
    render(<Recent onOpen={() => {}} refreshTrigger={0} more />);
    await screen.findAllByText(/blotto/i);
    expect(screen.queryByRole("button", { name: "show more" })).toBeNull();
  });
});
