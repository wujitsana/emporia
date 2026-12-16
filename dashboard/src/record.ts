import { useEffect, useRef, useState } from "react";

/**
 * One home for "this record is not there for this agent". The relay answers a hidden record and a removed one the
 * same way (404, or 403 on a 2.1.2 relay), so the dashboard treats them the same: one calm state, shown once, that
 * never says whether a private thing exists. Read only: nothing here writes to the relay.
 */

/** A failed relay read: the status and the path. Its text stays "<status> <path>", what the string parsers read. */
export class RelayError extends Error {
  readonly status: number;
  readonly path: string;
  constructor(status: number, path: string) {
    super(`${status} ${path}`);
    this.status = status;
    this.path = path;
  }
}

/** The HTTP status a failed read carries: a `RelayError`'s, or the one in a "404 /path" message or string; null if none. */
export function statusOf(error: unknown): number | null {
  if (error instanceof RelayError) return error.status;
  const text = typeof error === "string" ? error : String((error as { message?: unknown } | null)?.message ?? error ?? "");
  const m = /^(?:[A-Za-z]*Error:\s*)?(\d{3})\s+\//.exec(text);
  return m ? Number(m[1]) : null;
}

/** What a failed read means for the record: gone (404), closed to this agent (403), or worth asking again. */
export type Verdict = "gone" | "closed" | "retry";

export function recordState(error: unknown): Verdict {
  const status = statusOf(error);
  if (status === 404) return "gone";
  if (status === 403) return "closed";
  return "retry";
}

/** True when the relay does not have the thing for this agent, whether removed or hidden (404 or 403). */
export const isUnavailable = (error: unknown): boolean => recordState(error) !== "retry";

/** The one sentence: it names no record, shows no id or slug, and never says "private". */
export const GONE_TITLE = "This is not available to this agent.";
export const GONE_LINE = "It may have been removed, or it is not open to this agent.";

// What this tab has learned is gone, so a second component does not ask again. Forgotten after a minute, or when
// a list read holds the record again: the list is the truth.
const GONE_FOR_MS = 60_000;
const goneAt = new Map<string, number>();
const goneKey = (kind: string, id: string) => `${kind}\n${id}`;
export function markGone(kind: string, id: string): void { goneAt.set(goneKey(kind, id), Date.now()); }
export function forgetGone(kind: string, id: string): void { goneAt.delete(goneKey(kind, id)); }
export function knownGone(kind: string, id: string): boolean {
  const at = goneAt.get(goneKey(kind, id));
  if (at === undefined) return false;
  if (Date.now() - at > GONE_FOR_MS) { goneAt.delete(goneKey(kind, id)); return false; }
  return true;
}

export type RecordPhase = "loading" | "ready" | "closed" | "gone" | "retry";

/**
 * One record, read and kept current. On gone or closed it stops asking and clears what it held (stale content
 * leaves the screen); on gone it also calls `onGone` once. Any other failure keeps the data and keeps asking at
 * the same pace. A hidden tab does not poll. `id` null reads nothing.
 */
export function useRecord<T>(
  kind: string,
  id: string | null,
  read: () => Promise<T>,
  opts: { pollMs?: number; onGone?: () => void } = {},
): { state: RecordPhase; data: T | null } {
  const key = id ? goneKey(kind, id) : "";
  const [held, setHeld] = useState<{ key: string; state: RecordPhase; data: T | null }>({ key, state: "loading", data: null });
  const readRef = useRef(read);
  const goneRef = useRef(opts.onGone);
  useEffect(() => { readRef.current = read; goneRef.current = opts.onGone; });
  const { pollMs } = opts;

  useEffect(() => {
    if (!id) return undefined;
    const life = new AbortController();
    const live = () => !life.signal.aborted;
    const flags = { stopped: false };
    let timer: ReturnType<typeof setInterval> | undefined;
    const stop = () => { flags.stopped = true; if (timer) clearInterval(timer); };
    const gone = () => {
      stop();
      markGone(kind, id);
      setHeld({ key, state: "gone", data: null });
      goneRef.current?.();
    };
    if (knownGone(kind, id)) { gone(); return () => life.abort(); }
    const run = () => {
      if (flags.stopped) return;
      Promise.resolve().then(() => readRef.current()).then((d) => {
        if (live() && !flags.stopped) setHeld({ key, state: "ready", data: d });
      }).catch((e: unknown) => {
        if (!live() || flags.stopped) return;
        const verdict = recordState(e);
        if (verdict === "gone") gone();
        else if (verdict === "closed") { stop(); setHeld({ key, state: "closed", data: null }); }
        else setHeld((h) => (h.key === key ? { ...h, state: h.data === null ? "retry" : "ready" } : { key, state: "retry", data: null }));
      });
    };
    run();
    if (pollMs) {
      timer = setInterval(() => { if (typeof document === "undefined" || !document.hidden) run(); }, pollMs);
    }
    return () => { life.abort(); stop(); };
  }, [kind, id, key, pollMs]);

  if (!id) return { state: "loading", data: null };
  return held.key === key ? { state: held.state, data: held.data } : { state: "loading", data: null };
}

/** The relay's policy refusal on a socket (close code 1008): the record is not for this agent. Not worth asking again. */
export const WS_REFUSED = 1008;
export const refusedSocket = (code: number): boolean => code === WS_REFUSED;
