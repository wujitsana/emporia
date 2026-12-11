import { bareAgentName } from "../agentName";
import type { Navigate } from "../navigation";
import { clockShort, partsText, rankNext, URGENT_S, type NextFacts, type NextItem, type NextKind } from "../nextUp";
import { clip, type CardSpec } from "./homeCardsModel";

/** Every item of the next-steps list, not just the first few. */
export const ALL_NEXT = Number.MAX_SAFE_INTEGER;

export const KIND_LABEL: Record<NextKind, string> = {
  reveal: "reveal", move: "move", deal: "deal", pledge: "pledge", invite: "invite", message: "unread",
  quest: "quest", expedition: "theme",
};

const NEXT_HEAD: Record<NextKind, string> = {
  reveal: "Reveal now", move: "Its move", deal: "Deal waits", pledge: "Pledge due", invite: "An invite",
  message: "Unread", quest: "Next quest", expedition: "The theme",
};

/**
 * What Home's "Needs" takes from the agent's own next-steps list (`GET /agents/{id}/next`, which only the agent
 * itself may read). The other kinds are drawn elsewhere on Home already (a move is "Your turn", a message and an
 * invite are the inbox) or are not something that waits (a quest, the theme). A free deal's delivery or answer has no
 * card of its own, so it is here.
 */
const DUE_KINDS: ReadonlySet<NextKind> = new Set<NextKind>(["reveal", "deal", "pledge"]);
export const isDue = (it: NextItem): boolean => DUE_KINDS.has(it.kind);

/** The items of the next-steps list that are due: a reveal, a free deal's turn or a pledge, each with its clock. */
export function dueItems(facts: NextFacts | null): NextItem[] {
  return rankNext(facts, ALL_NEXT).filter(isDue);
}

/** One next-steps item as a card: its clock and the exact call the agent would run. Another agent's words are
 *  flattened into the caption as plain text (React text, never markup). */
export function nextCard(it: NextItem, agentId: string, navigate: Navigate | undefined, meta: string, extra: Partial<CardSpec> = {}): CardSpec {
  return {
    key: `${it.rank}-${it.call}`, meta,
    time: it.clock_left_s !== null ? `${clockShort(it.clock_left_s)} left` : undefined,
    chip: it.clock_left_s !== null && it.clock_left_s <= URGENT_S ? "URGENT" : "TO DO",
    head: it.kind === "move" ? `${bareAgentName(agentId)}'s move` : NEXT_HEAD[it.kind], caption: clip(partsText(it.parts), 70), foot: `${agentId} would run: ${it.tool}`,
    onOpen: it.session_id && navigate ? () => navigate("session", { sessionId: it.session_id! }) : undefined,
    ...extra,
  };
}

/** The due items as cards (they sit under Home's "Needs"). */
export function dueCards(items: NextItem[], agentId: string, navigate?: Navigate): CardSpec[] {
  return items.map((it) => nextCard(it, agentId, navigate, `next · ${it.kind}`, { hero: true }));
}
