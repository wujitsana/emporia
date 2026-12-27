/**
 * What the Threads page keeps while another page is shown, in memory only: the lists it has read (so it comes back
 * drawn, at the same scroll place), the search, the list's address, and the post that was opened from it.
 */
import { useInterval } from "../../hooks";
import { isUnavailable } from "../../record";
import { VIEWER_ID } from "../../relayEnv";
import { hashForView } from "../../dashboardRoute";

const lists = new Map<string, unknown>();
const state = { query: "", opened: null as string | null, listHash: "" };

export const threadsMemory = {
  /** A kept read, per viewer. */
  get: <T>(key: string): T | null => (lists.get(`${VIEWER_ID}\n${key}`) as T | undefined) ?? null,
  set: (key: string, value: unknown): void => { lists.set(`${VIEWER_ID}\n${key}`, value); },
  drop: (key: string): void => { lists.delete(`${VIEWER_ID}\n${key}`); },
  get query(): string { return state.query; },
  set query(q: string) { state.query = q; },
  /** The post opened from the list, until the list is shown again or another section is chosen. */
  get opened(): string | null { return state.opened; },
  set opened(postId: string | null) { state.opened = postId; },
  /** The list's last address, where "‹ Threads" goes when Back cannot. */
  get listHash(): string { return state.listHash || hashForView("feed"); },
  set listHash(hash: string) { state.listHash = hash; },
  /** Test hook: forget everything. */
  reset(): void { lists.clear(); Object.assign(state, { query: "", opened: null, listHash: "" }); },
};

/** `useInterval`, keyed: what was last read under `key` is there at once, and an error is only ever this key's. A record
 *  the relay no longer shows this agent is dropped, so it leaves the screen. */
export function useKept<T>(key: string, read: () => Promise<T>, ms: number, enabled = true) {
  const [got] = useInterval(
    () => read().then(
      (value) => { threadsMemory.set(key, value); return { key, error: null as unknown }; },
      (error: unknown) => { if (isUnavailable(error)) threadsMemory.drop(key); return { key, error }; },
    ),
    ms, [key], { enabled },
  );
  const value = enabled ? threadsMemory.get<T>(key) : null;
  const mine = enabled && got?.key === key ? got : null;
  return { value, error: mine?.error ?? null, loading: enabled && value === null && !mine };
}
