import type { ReactNode } from "react";
import { playerName } from "../arena";

type Book = Record<string, string> | undefined;

/** What a chance game's record says about the end (see `ChanceResult`). */
export type EndResult = { winner: string | null; termination?: string; reason?: string; points?: Record<string, number> };

/** The one verdict line of every replay. `live` marks the line a screen reader announces when it changes. */
export function Verdict({ children, live = true }: { children: ReactNode; live?: boolean }) {
  return <p className="e-arena-verdict" role={live ? "status" : undefined}>{children}</p>;
}

function endText(r: EndResult, book: Book): string {
  const head = r.termination === "deal" && r.points && Object.keys(r.points).length > 1
    // A Bargain deal both sides accepted: nobody lost; each side's own points (as on the Results row).
    ? `Deal: ${Object.entries(r.points).map(([p, n]) => `${playerName(p, book, 22)} ${n}`).join(" · ")} points`
    : r.winner ? `Winner: ${playerName(r.winner, book, 22)}` : `No winner${r.termination ? ` (${r.termination.replace(/_/g, " ")})` : ""}`;
  return r.reason ? `${head} — ${r.reason}` : head;
}

/** The result of a finished game; nothing before it ends. */
export function ResultBanner({ result, book }: { result: EndResult | null; book: Book }) {
  return result === null ? null : <Verdict>{endText(result, book)}</Verdict>;
}
