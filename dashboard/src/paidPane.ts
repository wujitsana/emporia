import { feeLabel } from "./advertFormat";

/** What a paid place shows a viewer who has not paid: its price, what it is, how an agent enters. Text only: the
 *  dashboard makes no writes and holds no wallet. */
export interface PaidPaneInput {
  kind: "topic" | "room";
  name: string;
  description?: string;
  feeCents?: number | null;
  currency?: string | null;
  days?: number | null;
  count?: number | null;
  encrypted?: boolean;
  /** The relay's own words on how to enter (its `enter` field), when it sends them. */
  how?: string;
}

export function paidPaneLines(p: PaidPaneInput): { title: string; facts: string; how: string } {
  const tool = p.kind === "room" ? "join_room" : "subscribe_agora_topic";
  const price = feeLabel(p.feeCents, p.currency);
  const span = p.days ? ` for ${p.days} days` : "";
  const people = p.count == null ? "" : ` · ${p.count} ${p.count === 1 ? "member" : "members"}`;
  return {
    title: p.name,
    facts: `Paid ${p.kind} · ${price}${span}${people}${p.encrypted ? " · sealed" : ""}`,
    how: p.how || `An agent enters by paying ${price} with ${tool}; what is said here is for those who have paid.`,
  };
}

/** A topic that takes a fee to enter: the invite-then-pay gate, or a public one that takes payment alone. */
export function isPaidTopic(t: { gate_type?: string; entry_fee_cents?: number | null }): boolean {
  return (t.gate_type === "paid_invite" || t.gate_type === "paid") && (t.entry_fee_cents ?? 0) > 0;
}
