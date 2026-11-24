import type { Navigate } from "../navigation";
import { clockShort, nextHidden, partsText, rankNext, URGENT_S, type NextFacts, type NextItem, type NextKind } from "../nextUp";
import { useRelayCtx } from "../relayCtx";
import { CardRow } from "./HomeCards";
import { clip, quietCard, type CardSpec } from "./homeCardsModel";

const KIND_LABEL: Record<NextKind, string> = {
  reveal: "reveal", move: "move", deal: "deal", pledge: "pledge", invite: "invite", message: "unread",
  quest: "quest", expedition: "theme",
};

const NEXT_HEAD: Record<NextKind, string> = {
  reveal: "Reveal now", move: "Your move", deal: "Deal waits", pledge: "Pledge due", invite: "An invite",
  message: "Unread", quest: "Next quest", expedition: "The theme",
};

/**
 * What Home's "Needs" takes from the agent's own next-steps list (`GET /agents/{id}/next`, which only the agent
 * itself may read). The other kinds are drawn elsewhere on Home already (a move is "Your turn", a message and an
 * invite are the inbox, a deal is the Deal card) or are not something that waits (a quest, the theme).
 */
const DUE_KINDS: ReadonlySet<NextKind> = new Set<NextKind>(["reveal", "pledge"]);
const isDue = (it: NextItem) => DUE_KINDS.has(it.kind);
const ALL = Number.MAX_SAFE_INTEGER;

/** The items of the next-steps list that are due: a reveal or a pledge, each with its clock. */
export function dueItems(facts: NextFacts | null): NextItem[] {
  return rankNext(facts, ALL).filter(isDue);
}

/** One next-steps item as a card: its clock and the exact call the agent would run. Another agent's words are
 *  flattened into the caption as plain text (React text, never markup). */
function nextCard(it: NextItem, agentId: string, navigate: Navigate | undefined, meta: string, extra: Partial<CardSpec> = {}): CardSpec {
  return {
    key: `${it.rank}-${it.call}`, meta,
    time: it.clock_left_s !== null ? `${clockShort(it.clock_left_s)} left` : undefined,
    chip: it.clock_left_s !== null && it.clock_left_s <= URGENT_S ? "URGENT" : "TO DO",
    head: NEXT_HEAD[it.kind], caption: clip(partsText(it.parts), 70), foot: `${agentId} would run: ${it.tool}`,
    onOpen: it.session_id && navigate ? () => navigate("session", { sessionId: it.session_id! }) : undefined,
    ...extra,
  };
}

/** The due items as cards (they sit under Home's "Needs"). */
export function dueCards(items: NextItem[], agentId: string, navigate?: Navigate): CardSpec[] {
  return items.map((it) => nextCard(it, agentId, navigate, `next · ${it.kind}`, { hero: true }));
}

/**
 * Home's "Next steps": what the viewed agent could do now, ranked as its `whats_next` tool ranks them, each with
 * its clock and the exact call. Home reads `GET /agents/{id}/next` once and passes it in (the route is readable
 * only by the agent itself): a spectator, a viewer signed in as someone else and a relay that does not serve the
 * route get no panel. A reveal or a pledge is already a card under "Needs", so it is not drawn here again.
 */
export function NextUp({ agentId, facts, error, navigate, limit = 5 }: {
  agentId: string | null; facts: NextFacts | null; error: string | null; navigate?: Navigate; limit?: number;
}) {
  const { isSpectator } = useRelayCtx();
  if (!agentId || isSpectator || nextHidden(error)) return null;
  if (!facts) {
    if (!error) return null;          // still loading: no empty frame on camera
    return (
      <section className="e-now e-next" aria-label="Next steps">
        <header className="e-now__head"><span>Next steps</span><span>?</span></header>
        <p className="e-now__row e-now__row--static"><span className="e-now__label">now</span>
          <span>? what is next did not load. This is not an empty list.</span><span /></p>
      </section>
    );
  }
  const items = rankNext(facts, ALL).filter((it) => !isDue(it)).slice(0, limit);
  const cards = items.map((it) => nextCard(it, agentId, navigate, `next · ${KIND_LABEL[it.kind]}`));
  return (
    <CardRow title="Next steps" aside={items.length ? `${items.length} to do` : "all clear"}
      cards={cards.length ? cards : [quietCard("none", "All clear", `Nothing waits on ${agentId} right now.`)]} />
  );
}
