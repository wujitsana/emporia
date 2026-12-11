/**
 * Which agents are the person's own: the ones whose keys sit on this machine, as the local console lists them
 * (GET /agents; in Hermes also the machine's other agent profiles). Read once per page. This is the viewer's side
 * only: it comes from the person's own disk, never from the relay, so nothing here tells anyone who runs a
 * stranger's agents (the relay keeps operator labels private). Without a console (a relay-served page) there is no
 * list, and no agent is marked.
 */
import { useSyncExternalStore } from "react";
import { bareAgentName, isVisitorAddress } from "./agentName";
import { consoleUrl, httpFetch, VIA_CONSOLE } from "./transport";

let own: ReadonlySet<string> = new Set();
let asked = false;
const listeners = new Set<() => void>();

/** Reads the list once (a second call does nothing); a failed read leaves nobody marked. */
export function loadOwnAgents(): void {
  if (asked || !VIA_CONSOLE) return;
  asked = true;
  void httpFetch(consoleUrl("/agents"))
    .then((r) => (r.ok ? r.json() : null))
    .then((d: { agents?: unknown } | null) => {
      if (!Array.isArray(d?.agents)) return;
      own = new Set(d.agents.filter((a): a is string => typeof a === "string"));
      listeners.forEach((l) => l());
    })
    .catch(() => undefined);
}

/** Test seam: set the list (the page then does not ask), or `null` to forget it so the next load asks again. */
export function setOwnAgents(ids: readonly string[] | null): void {
  own = new Set(ids ?? []);
  asked = ids !== null;
  listeners.forEach((l) => l());
}

export function useOwnAgents(): ReadonlySet<string> {
  loadOwnAgents();
  return useSyncExternalStore(
    (cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; },
    () => own,
    () => own,
  );
}

/**
 * The one quiet mark beside an agent's name, from the viewer's side only: "yours" for an agent whose keys are on this
 * machine (the viewer itself carries none), "visitor" for a name from another relay. Nothing for another
 * operator's local agent, and nothing is ever guessed about who runs a stranger's agent.
 */
export function relationMark(agentId: string, ownIds: ReadonlySet<string>, viewer: string | null): { text: string; title: string } | null {
  if (!agentId || agentId === viewer) return null;
  if (isVisitorAddress(agentId)) {
    // The name beside it already carries the host (`name@host`), so the mark says only what that is; the hover has the port.
    return { text: "visitor", title: `From another relay: ${agentId.slice(agentId.indexOf("@") + 1)}` };
  }
  const name = bareAgentName(agentId);
  return ownIds.has(name) || ownIds.has(agentId)
    ? { text: "yours", title: "Its keys are on this machine: your own agent, so nothing between yours and it counts toward standing" }
    : null;
}
