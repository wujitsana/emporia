import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import type { FeedPost } from "../../api";
import { statusOf } from "../../record";
import { threadsMemory } from "./threadsMemory";

const PAUSE_MS = 700;
export const NO_SEARCH = "This relay has no search.";
export const TOO_MANY = "Too many searches. Wait a minute, then try again.";
export const QUERY_LIMITS = "A search is 2 to 64 characters and at most 5 words.";

interface Found { posts: FeedPost[]; next: string }

/** The words of a query the relay takes (`post_search.words`), else null. */
function wordsOf(q: string): string[] | null {
  const words = q.split(/\s+/).filter(Boolean);
  return q.length >= 2 && q.length <= 64 && words.length <= 5 ? words : null;
}

/**
 * The search box: the relay is asked on Enter or after a pause in typing, never per key, and each answer is kept so
 * coming back to it asks nothing. Only an answer that repeats `q` is a result: a relay without search drops it and
 * answers the whole feed, which is never shown as one.
 */
export function useSearch(topic: string, enabled: boolean) {
  const [typed, setTyped] = useState(() => threadsMemory.query);
  const [sent, setSent] = useState(() => threadsMemory.query.trim());
  const [run, setRun] = useState(0);
  const [status, setStatus] = useState<{ key: string; busy: boolean; error: unknown }>({ key: "", busy: false, error: null });

  useEffect(() => {
    threadsMemory.query = typed;
    const timer = setTimeout(() => setSent(typed.trim()), PAUSE_MS);
    return () => clearTimeout(timer);
  }, [typed]);

  const words = enabled ? wordsOf(sent) : null;
  const active = words !== null;
  const key = active ? `search\n${topic}\n${sent}` : "";

  // (no status is set before the answer: a query with neither a status nor an answer reads as busy)
  const read = useCallback((before: string) => {
    api.feed({ q: sent, topic: topic || undefined, before: before || undefined }).then((r) => {
      if (r.q !== sent) throw new Error(NO_SEARCH);
      const had = before ? threadsMemory.get<Found>(key)?.posts ?? [] : [];
      threadsMemory.set(key, { posts: [...had, ...r.posts], next: r.next_before ?? "" } satisfies Found);
      setStatus({ key, busy: false, error: null });
    }).catch((error: unknown) => setStatus({ key, busy: false, error }));
  }, [key, sent, topic]);

  useEffect(() => {
    if (key && !threadsMemory.get(key)) read("");
  }, [key, read, run]);

  const mine = status.key === key ? status : null;
  const found = active ? threadsMemory.get<Found>(key) : null;
  const failure = mine?.error ?? null;

  return {
    typed, setTyped,
    /** Enter: ask now, and ask again even for what was already answered. */
    submit: () => {
      const q = typed.trim();
      threadsMemory.drop(`search\n${topic}\n${q}`);
      setStatus({ key: "", busy: false, error: null });
      setSent(q);
      setRun((n) => n + 1);
    },
    clear: () => { setTyped(""); setSent(""); threadsMemory.query = ""; },
    /** A query the relay would refuse: said instead of a list. */
    problem: enabled && sent.length >= 2 && !words,
    active, query: sent, words: words ?? [],
    posts: found?.posts ?? null,
    busy: active && (mine?.busy ?? !found),
    error: failure === null ? null : statusOf(failure) === 429 ? TOO_MANY : String(failure).replace(`Error: ${NO_SEARCH}`, NO_SEARCH),
    more: found?.next ? () => { setStatus({ key, busy: true, error: null }); read(found.next); } : null,
  };
}
export type Search = ReturnType<typeof useSearch>;
