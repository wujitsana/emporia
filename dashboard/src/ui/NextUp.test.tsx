import { describe, expect, it, vi } from "vitest";

import { dueCards, dueItems } from "./NextUp";

// The part of the agent's own next-steps list that Home's "Needs alpha" draws: a reveal or a pledge that is due.
// A move, an invite, a message or a deal is drawn from the inbox and the sessions already; a quest is not a wait.
const facts = {
  agent_id: "alpha",
  sessions: [
    { session_id: "s-1", module_type: "emporia:blotto:v2", status: "active", move: "reveal", clock_left_s: 200 },
    { session_id: "s-3", module_type: "emporia:blotto:v2", status: "active", move: "commit", clock_left_s: 900 },
  ],
  inbox: { invites: [{ type: "challenge", session_id: "s-2", from: "mallory", module_type: "emporia:chess:v1" }] },
};

describe("Home's due steps", () => {
  it("keeps the reveal and leaves the move and the invite to the cards that already show them", () => {
    const items = dueItems(facts);
    expect(items.map((i) => i.kind)).toEqual(["reveal"]);
  });

  it("makes a card with its clock, urgent inside five minutes, and opens the game", () => {
    const navigate = vi.fn();
    const [card] = dueCards(dueItems(facts), "alpha", navigate);
    expect(card.head).toBe("Reveal now");
    expect(card.time).toBe("3 min left");
    expect(card.chip).toBe("URGENT");
    expect(card.foot).toBe("alpha would run: reveal_move");
    card.onOpen?.();
    expect(navigate).toHaveBeenCalledWith("session", { sessionId: "s-1" });
  });

  it("is empty with no facts or nothing due", () => {
    expect(dueItems(null)).toEqual([]);
    expect(dueItems({ agent_id: "alpha", sessions: [], inbox: {} })).toEqual([]);
  });
});
