import { playerName } from "../arena";

type Book = Record<string, string> | undefined;

/** What a game's record says about the end (see `ChanceResult`); the relay's own words, never a computed one. */
export type EndResult = { winner: string | null; termination?: string; reason?: string; points?: Record<string, number> };

/** The one verdict line of a finished game: the Results row's words (a deal is not a win). */
export function endText(r: EndResult, book: Book): string {
  const head = r.termination === "deal" && r.points && Object.keys(r.points).length > 1
    // A Bargain deal both sides accepted: nobody lost; each side's own points (as on the Results row).
    ? `Deal: ${Object.entries(r.points).map(([p, n]) => `${playerName(p, book, 22)} ${n}`).join(" · ")} points`
    : r.winner ? `Winner: ${playerName(r.winner, book, 22)}` : `No winner${r.termination ? ` (${r.termination.replace(/_/g, " ")})` : ""}`;
  return r.reason ? `${head} — ${r.reason}` : head;
}
