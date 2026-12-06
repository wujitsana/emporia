// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Session } from "../api";
import { MatchView } from "./ArenaMatch";

// A game the relay does not run is served as stored, with a note and no outcome.
const NOTE = "the rules of emporia:future:v9 are not run here; this is the record as stored";
const stored = {
  session_id: "s-stored-1", module_type: "emporia:future:v9", status: "completed", participants: ["alpha", "beta"],
  current_agent: "alpha", step_number: 7, created_at: "2026-11-05T10:00:00Z", state: { board: "kept as it was" }, note: NOTE,
} as Session;

vi.mock("./useLiveMatch", () => ({
  useLiveMatch: (initial: Session) => ({ session: initial, actions: [], loaded: true, failed: true, wsLive: false }),
}));
vi.mock("../useSaid", () => ({ useSaid: () => ({ messages: [], opened: {} }) }));
vi.mock("./GameTalk", () => ({ AfterTheGame: () => <p>AFTER THE GAME</p>, SaidLine: () => null }));
vi.mock("./TableTalk", () => ({ TableTalk: () => null }));
vi.mock("./AuditBadge", () => ({ AuditBadge: () => null }));
vi.mock("./VerifyBadge", () => ({ VerifyBadge: () => null }));
vi.mock("../api", async (orig) => ({ ...(await orig<object>()), api: { sessionModels: vi.fn(() => Promise.reject(new Error("no"))) } }));

afterEach(cleanup);

describe("a session whose game the relay does not run", () => {
  it("shows the stored record and the relay's note, with no replay board", () => {
    const { container } = render(<MatchView session={stored} step={null} onStep={() => {}} />);
    expect(screen.getByRole("note").textContent).toBe(NOTE);
    expect(screen.getByText("emporia:future:v9")).toBeTruthy();
    expect(screen.getByLabelText("Stored state").textContent).toContain("kept as it was");
    expect(container.querySelector('[role="toolbar"]')).toBeNull();
    expect(screen.queryByText("AFTER THE GAME")).toBeNull();
  });

  it("goes on drawing a session without a note as before", () => {
    render(<MatchView session={{ ...stored, note: undefined } as Session} step={null} onStep={() => {}} />);
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.getByText("AFTER THE GAME")).toBeTruthy();
  });
});
