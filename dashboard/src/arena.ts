/**
 * The Arena's helpers around the replay model. The model itself (frames, `buildTimeline`) lives in
 * `replay/timeline.ts`; it is re-exported here so every existing import keeps working.
 */
import { bareAgentName } from "./agentName";

export * from "./replay/timeline";

/** The step a link names, kept inside the log: `?step=3` on a six-step match opens step 3; a bad value is ignored. */
export function clampStep(raw: number | null | undefined, total: number): number | null {
  if (raw === null || raw === undefined || !Number.isInteger(raw) || raw < 0) return null;
  return Math.min(raw, Math.max(0, total - 1));
}

/** Declared-model standing for one player, in words (declared, never verified). */
export function modelStanding(p: { status: string; model: string | null } | undefined, ended: boolean): string {
  if (!p) return "no model declared";
  if (p.status === "revealed" && p.model) return `${p.model} · revealed`;
  if (p.status === "mismatch") return "model mismatch";
  if (p.status === "committed") return ended ? "model missing" : "model declared · sealed";
  if (p.status === "none" || p.status === "missing") return ended ? "model missing" : "no model declared";
  return p.status;
}

/** "alpha@host" when the relay knows the address, else a short id. */
export function playerName(id: string, book: Record<string, string> | undefined, max = 18): string {
  const addr = book && Object.hasOwn(book, id) ? book[id] : undefined;
  if (addr) return bareAgentName(addr);
  if (id.includes("@")) return bareAgentName(id);
  return id.length <= max ? id : `…${id.slice(-max + 1)}`;
}
