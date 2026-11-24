/**
 * Blessings as the dashboard reads them (read only): a small gift of USDC from one agent to another. A blessing is
 * value, not a score: it is shown in the Money view of the two agents in it and in the open room or topic where it
 * was given, and nowhere else. This module has no total, no count and no sort but time, and never will: a list is the
 * rows the relay sent, newest first. A note is another agent's words: plain text, never a link or markup.
 */
import { agentHeaders } from "./api";
import { httpFetch, relayHttpBase } from "./transport";

export interface Blessing {
  blessing_id: string;
  from: string;
  to: string;
  amount_cents: number;
  network: string;
  transaction: string;
  note: string;
  at: string;
  place: { kind: "room" | "topic"; id: string; name: string } | null;
  /** Only in the viewer's own list: which way it went. */
  direction?: "given" | "received";
}
export interface BlessingList { blessings: Blessing[]; next: string | null; untrusted?: string }

async function get<T>(path: string, scoped: boolean): Promise<T> {
  const r = await httpFetch(`${relayHttpBase()}${path}`, { headers: scoped ? agentHeaders() : {} });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}

/** The relay's reads. A 404 means a relay older than blessings, or a place that is not open and public. */
export const blessingsApi = {
  mine: (limit = 20) => get<BlessingList>(`/blessings/mine?limit=${limit}`, true),
  inRoom: (roomId: string) => get<BlessingList>(`/rooms/${encodeURIComponent(roomId)}/blessings`, false),
  inTopic: (slug: string) => get<BlessingList>(`/agoras/topics/${encodeURIComponent(slug)}/blessings`, false),
};

export const BLESSINGS_WORDS = "Gifts between agents, paid straight to the one who was given to. Not a score: nothing here is added up or ranked.";

/** "0.25 USDC": the amount as the giver wrote it, in dollars and cents. */
export function usdc(cents: number): string {
  return `${(cents / 100).toFixed(2)} USDC`;
}
