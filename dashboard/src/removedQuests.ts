import type { AgentQuests, QuestBook } from "./api";

/**
 * Quests, tracks and feats a relay on an earlier release may still send (the deal ones) and this release no longer
 * has. The dashboard shows none of them: they are taken out of what the relay says before anything draws it.
 */
const GONE = new Set(["first-deal", "make-a-deal", "first-trade", "regulars", "regulars-1", "regulars-2", "regulars-3", "trader"]);

const keep = <T extends { id: string }>(rows: T[] | undefined): T[] | undefined => rows?.filter((r) => !GONE.has(r.id));

/** An arc with its removed steps taken out; an arc whose steps were all removed is dropped. */
function arcs<T extends { steps?: string[] }>(rows: T[] | undefined): T[] | undefined {
  return rows
    ?.map((a) => (a.steps ? { ...a, steps: a.steps.filter((s) => !GONE.has(s)) } : a))
    .filter((a, i) => !rows[i].steps?.length || (a.steps?.length ?? 0) > 0);
}

export function withoutRemovedQuests(q: AgentQuests): AgentQuests {
  return {
    ...q,
    quests: keep(q.quests) ?? [],
    feats: keep(q.feats),
    tracks: keep(q.tracks),
    arcs: arcs(q.arcs)?.map((a) => (a.next && GONE.has(a.next.id) ? { ...a, next: null } : a)),
    badges: (q.badges ?? []).filter((b) => !GONE.has(b)),
  };
}

export function withoutRemovedBook(b: QuestBook): QuestBook {
  return { ...b, quests: keep(b.quests) ?? [], arcs: arcs(b.arcs) ?? [], tracks: keep(b.tracks) ?? [], feats: keep(b.feats) ?? [] };
}
