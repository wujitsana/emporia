import { useEffect, useState } from "react";
import { api } from "./api";
import type { Session, SessionAction } from "./api";
import { buildTimeline, type Timeline } from "./arena";
import { chessTimeline } from "./replay/chessTimeline";

/** One game as the relay records it: the session and its action log (read only). */
export interface SessionRecord { session: Session; actions: SessionAction[] }

const cache = new Map<string, Promise<SessionRecord>>();

const defaultRead = (id: string): Promise<SessionRecord> =>
  Promise.all([api.session(id), api.sessionActions(id)]).then(([session, r]) => ({ session, actions: r.actions }));

/**
 * One game's session and actions, fetched once per id and kept for the page's life (a Lore plate reads through
 * here). A failed read is forgotten so the next ask retries.
 */
export function loadSessionRecord(id: string, read: (id: string) => Promise<SessionRecord> = defaultRead): Promise<SessionRecord> {
  let p = cache.get(id);
  if (!p) {
    p = read(id);
    cache.set(id, p);
    const mine = p;
    mine.catch(() => { if (cache.get(id) === mine) cache.delete(id); });
  }
  return p;
}

/** For tests: forget what was read. */
export function _clearSessionRecords(): void { cache.clear(); }

/** The game's timeline, chess included: the same pick the match page makes. */
export function timelineOf(rec: SessionRecord): Timeline {
  return rec.session.module_type.includes("chess") ? chessTimeline(rec.session, rec.actions) : buildTimeline(rec.session, rec.actions);
}

/** `rec` is null while loading; `failed` when it could not be read. */
export function useSessionRecord(id: string, read?: (id: string) => Promise<SessionRecord>): { rec: SessionRecord | null; failed: boolean } {
  const [state, setState] = useState<{ id: string; rec: SessionRecord | null; failed: boolean }>({ id, rec: null, failed: false });
  useEffect(() => {
    let live = true;
    loadSessionRecord(id, read).then((rec) => { if (live) setState({ id, rec, failed: false }); })
      .catch(() => { if (live) setState({ id, rec: null, failed: true }); });
    return () => { live = false; };
  }, [id, read]);
  return state.id === id ? state : { rec: null, failed: false };
}
