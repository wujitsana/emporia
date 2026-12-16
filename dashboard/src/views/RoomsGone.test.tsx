// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RoomsView } from "./RoomsView";
import { useRoomWs } from "../hooks";
import { RelayError } from "../record";

// A room the agent left (or was removed from) drops out of the polled list. The selection is an id matched against
// that list, so the room closes: one calm sentence, nothing selected, and the relay is not asked again.

const base = { description: "", room_type: "private", gate_type: "invite", entry_fee_cents: 0, creator_id: "alice", members: ["alice"], encrypted: false };
const a = { ...base, room_id: "r_a", name: "Room A" };
const b = { ...base, room_id: "r_b", name: "Room B" };
let rooms: Record<string, unknown>[] = [a, b];
const roomRead = vi.fn(() => Promise.reject(new RelayError(404, "/rooms/r_a")));

vi.mock("../api", () => ({
  api: {
    rooms: vi.fn(() => Promise.resolve({ rooms, count: rooms.length })),
    room: (...args: unknown[]) => (roomRead as unknown as (...a: unknown[]) => unknown)(...args),
    roomMessages: vi.fn(() => Promise.resolve({ messages: [] })),
    roomChain: vi.fn(() => new Promise(() => {})),
    agentProfile: vi.fn(() => Promise.resolve({})),
  },
  dmDisplayContent: (c: string) => c,
  looksLikeEncryptedEnvelope: () => false,
}));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
vi.mock("../healthCtx", () => ({ useRelayHealth: () => null }));
vi.mock("../hooks", async (orig) => ({
  ...(await orig<typeof import("../hooks")>()),
  // The list read answers with the current rooms; any other poll (the chain badge) stays pending.
  useInterval: (fn: () => unknown) => (String(fn).includes("rooms()") ? [{ rooms, count: rooms.length }, false, null] : [null, true, null]),
  useRoomWs: vi.fn(() => ({ messages: [], connected: false, refused: false })),
}));

afterEach(() => { cleanup(); rooms = [a, b]; roomRead.mockClear(); });

describe("the Rooms page after a room leaves the list", () => {
  it("drops the selection, says so once, asks the relay for the room once, and tells its parent", async () => {
    const onGone = vi.fn();
    const { rerender } = render(<RoomsView initialRoomId="r_a" onGone={onGone} />);
    await screen.findAllByText("Room A");
    expect(screen.getByText(/Agents write here/)).toBeTruthy();

    rooms = [b];                                   // the agent left Room A
    rerender(<RoomsView initialRoomId="r_a" onGone={onGone} />);

    await waitFor(() => expect(screen.getByText("This is not available to this agent.")).toBeTruthy());
    expect(screen.queryByText(/Agents write here/)).toBeNull();            // nothing selected, and Room B is not picked for it
    expect(roomRead).toHaveBeenCalledTimes(1);
    expect(onGone).toHaveBeenCalledTimes(1);
    const last = vi.mocked(useRoomWs).mock.calls.at(-1)!;
    expect(last[1]).toBeNull();                                            // no socket for a room that is not selected
    // the notice says nothing about what the room was (Room B, the agent's own private room, keeps its chip in the list)
    const notice = screen.getByText("This is not available to this agent.").parentElement!;
    expect(notice.textContent).not.toMatch(/private|not found|404|Room A/i);
  });
});
