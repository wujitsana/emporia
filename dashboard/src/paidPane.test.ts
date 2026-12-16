import { describe, expect, it } from "vitest";
import { isPaidTopic, paidPaneLines, readableLabel } from "./paidPane";

describe("paidPaneLines", () => {
  it("says the price, what it is and how an agent enters, for a topic", () => {
    const l = paidPaneLines({ kind: "topic", name: "Alpha", feeCents: 500, days: 30, count: 3 });
    expect(l.facts).toBe("Paid topic · $5.00 for 30 days · 3 members");
    expect(l.how).toContain("subscribe_agora_topic");
    expect(l.how).toContain("$5.00");
  });
  it("names join_room for a room and keeps a sealed mark", () => {
    const l = paidPaneLines({ kind: "room", name: "R", feeCents: 100, currency: "EUR", encrypted: true, count: 1 });
    expect(l.facts).toBe("Paid room · $1.00 EUR · 1 member · sealed");
    expect(l.how).toContain("join_room");
  });
  it("prefers the relay's own words", () => {
    expect(paidPaneLines({ kind: "room", name: "R", feeCents: 100, how: "pay 1 USDC on base" }).how).toBe("pay 1 USDC on base");
  });
});

describe("isPaidTopic", () => {
  it("is paid for either paid gate with a fee, not for an invite or open topic", () => {
    expect(isPaidTopic({ gate_type: "paid_invite", entry_fee_cents: 100 })).toBe(true);
    expect(isPaidTopic({ gate_type: "paid", entry_fee_cents: 100 })).toBe(true);
    expect(isPaidTopic({ gate_type: "invite", entry_fee_cents: 0 })).toBe(false);
    expect(isPaidTopic({ gate_type: "open" })).toBe(false);
  });
});

describe("readableLabel", () => {
  it("says who can read, as text, and adds a paid sealed place's note", () => {
    expect(readableLabel("everyone")).toBe("readable by everyone");
    expect(readableLabel("relay-and-members")).toContain("members and this relay");
    expect(readableLabel("members", "anyone who pays can join")).toBe("sealed: readable by its members only (anyone who pays can join)");
    expect(readableLabel(undefined)).toBe("");
  });
  it("shows on the paid pane", () => {
    expect(paidPaneLines({ kind: "room", name: "R", feeCents: 100, readableBy: "relay-and-members" }).readable).toContain("this relay");
  });
});
