/**
 * The relay's result of a game, in one place: what the action that ended it carried, else, for a completed session
 * that no action ended (a clock ran out), the session's own `outcome`, the same shape. Every reader of a result takes
 * it from here. A board shows it at its last step only; an older relay sends no `outcome`, and then there is none.
 */
import type { Session, SessionAction } from "./api";

export type GameResult = Record<string, unknown>;

const isResult = (v: unknown): v is GameResult => !!v && typeof v === "object" && !Array.isArray(v) && Object.keys(v).length > 0;

export function gameResult(session: Pick<Session, "status" | "outcome"> | undefined, actions: SessionAction[] | null | undefined): GameResult | null {
  for (let k = (actions?.length ?? 0) - 1; k >= 0; k--) {
    const r = (actions![k].result?.artifacts as { result?: unknown } | undefined)?.result;
    if (isResult(r)) return r;
  }
  return session?.status === "completed" && isResult(session.outcome) ? session.outcome : null;
}
