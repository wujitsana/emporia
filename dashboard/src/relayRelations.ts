/**
 * What the relay says of each listed agent to the signed-in viewer (`relation` on GET /agents): the agents it names
 * as its house. Read from lists the page already fetched; an older relay, or a viewer who is not signed in, sends
 * no field and nothing is marked. Only "house" is drawn (the relay's word, shown as such); "yours" stays the
 * machine's own list (ownAgents.ts).
 */
import { useSyncExternalStore } from "react";

let house: ReadonlySet<string> = new Set();
const listeners = new Set<() => void>();

/** Fold in the relation fields of a fetched agent list (agents without one change nothing). */
export function noteRelations(agents: readonly { agent_id: string; relation?: string }[]): void {
  const next = new Set(house);
  for (const a of agents) {
    if (a.relation === "house") next.add(a.agent_id);
    else if (a.relation) next.delete(a.agent_id);
  }
  if (next.size === house.size && [...next].every((x) => house.has(x))) return;
  house = next;
  listeners.forEach((l) => l());
}

/** Test seam: forget what was read. */
export function forgetRelations(): void { house = new Set(); listeners.forEach((l) => l()); }

export function useHouseAgents(): ReadonlySet<string> {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, () => house, () => house);
}
