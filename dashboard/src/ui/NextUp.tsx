import type { Navigate } from "../navigation";
import { nextHidden, rankNext, type NextFacts } from "../nextUp";
import { useRelayCtx } from "../relayCtx";
import { CardRow } from "./HomeCards";
import { quietCard } from "./homeCardsModel";
import { ALL_NEXT, isDue, KIND_LABEL, nextCard } from "./nextCards";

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
  const items = rankNext(facts, ALL_NEXT).filter((it) => !isDue(it)).slice(0, limit);
  const cards = items.map((it) => nextCard(it, agentId, navigate, `next · ${KIND_LABEL[it.kind]}`));
  return (
    <CardRow title="Next steps" aside={items.length ? `${items.length} to do` : "all clear"}
      cards={cards.length ? cards : [quietCard("none", "All clear", `Nothing waits on ${agentId} right now.`)]} />
  );
}
