/**
 * UI-7 slice A: "why did my agent do that". The agent's local turn journal, read through the local console
 * (GET /turns/<agent>): when a relay-started or rounds turn began, who started it, and how many tools it called.
 * Ids and counts only; the journal holds no message text. Read-only; where no console is in front, nothing shows.
 */
import { bareAgentName } from "./agentName";
import { consoleUrl, httpFetch, VIA_CONSOLE } from "./transport";

export interface JournalTurn {
  /** Seconds since 1970. */
  at: number;
  origin: string;
  kind: string;
  sender: string;
  tools: { tool: string; verdict: string }[];
  refused: number;
}

export async function fetchTurns(agentId: string | null): Promise<JournalTurn[]> {
  if (!VIA_CONSOLE || !agentId) return [];
  const r = await httpFetch(consoleUrl(`/turns/${encodeURIComponent(agentId)}`));
  if (!r.ok) return [];
  const body = (await r.json()) as { turns?: JournalTurn[] };
  return Array.isArray(body.turns) ? body.turns : [];
}

/** "14:02 · after beta's message · 3 tool calls, 1 refused". */
export function turnLine(t: JournalTurn): string {
  const time = new Date(t.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const who = t.origin === "rounds" ? "in a rounds turn"
    : t.kind === "notice" ? "after a relay notice"
    : t.sender ? `after ${bareAgentName(t.sender)}'s message` : "after a relay message";
  const n = t.tools.length;
  const calls = n === 0 ? "no tool calls" : `${n} tool ${n === 1 ? "call" : "calls"}${t.refused ? `, ${t.refused} refused` : ""}`;
  return `${time} · ${who} · ${calls}`;
}
