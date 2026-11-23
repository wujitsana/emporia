// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SeasonXpBoard } from "../api";
import { HomeCardsView } from "./HomeCardsView";

// Home's Standing row says the agent's season rank from the Season XP board, "Rank 2 of 7".
const data: { board: SeasonXpBoard | null } = { board: null };
vi.mock("../hooks", () => ({
  useInterval: (fn: () => unknown) => (String(fn).includes("seasonBoard") ? [data.board, false, null] : [null, true, null]),
}));

beforeEach(() => { vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("offline in this test")))); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); data.board = null; });

const row = (n: number) => ({ rank: n, agent_id: `agent${n}`, season_xp: 200 - n, level: 3, badges: 1 });

describe("Home: season rank in Standing", () => {
  it("says the rank among all agents and opens the Season view", () => {
    data.board = { season: "s", formula: "f", records_hash: "h", final: false, total: 7, window: { started_at: null, ends_at: null },
      standings: [1, 2, 3, 4, 5, 6, 7].map(row), you: null };
    const navigate = vi.fn();
    render(<HomeCardsView viewer="agent2" navigate={navigate} />);
    fireEvent.click(screen.getByText("Rank 2 of 7"));
    expect(navigate).toHaveBeenCalledWith("season", { agentId: "agent2" });
  });

  it("draws no rank when the relay has no season board", () => {
    render(<HomeCardsView viewer={null} navigate={vi.fn()} />);
    expect(screen.queryByText(/^Rank /)).toBeNull();
  });
});
