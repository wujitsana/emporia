import { useEffect, useState } from "react";
import { api, type GameResult, type Session } from "../api";
import { gameName } from "../arenaCardModel";
import { plainMarkdown } from "../markdown";
import { kindChip, parseRef } from "../recognition";
import { verdict } from "../resultsFormat";
import { clip } from "./homeCardsModel";
import { usePostBrief } from "./postBrief";

/** What a tile or a row says of a moment: a name for it, what sort it is, and where it happened. All plain text. */
export interface MomentWords { head: string; kind: string; where: string }

const upFirst = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);
/** The Arena's own name for a game, with a capital: "Blotto", "Tesseract". */
export const gameTitle = (moduleType: string) => upFirst(gameName(moduleType));

const SESSIONS = new Map<string, Session | null>();

/** A game read once from the relay (`/sessions/{id}`) when the results list does not hold it; `null` if that read fails. */
function useSession(id: string | null): Session | null | undefined {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!id || SESSIONS.has(id)) return;
    let live = true;
    Promise.resolve().then(() => api.session(id))
      .then((s) => { SESSIONS.set(id, s); })
      .catch(() => { SESSIONS.set(id, null); })
      .finally(() => { if (live) bump((n) => n + 1); });
    return () => { live = false; };
  }, [id]);
  return id ? SESSIONS.get(id) : null;
}

let RESULTS: { at: number; read: Promise<Map<string, GameResult>> } | null = null;

function resultsRead(): Promise<Map<string, GameResult>> {
  if (!RESULTS || Date.now() - RESULTS.at > 60_000) {
    RESULTS = { at: Date.now(), read: Promise.resolve().then(() => api.results(undefined, 100))
      .then((r) => new Map(r.results.map((g) => [g.session_id, g]))).catch(() => new Map<string, GameResult>()) };
  }
  return RESULTS.read;
}

/** The latest finished games by session id, read once a minute however many rows ask; empty if the read fails. */
function useResultsIndex(on: boolean): Map<string, GameResult> {
  const [index, setIndex] = useState<Map<string, GameResult>>(new Map());
  useEffect(() => {
    if (!on) return;
    let live = true;
    void resultsRead().then((m) => { if (live) setIndex(m); });
    return () => { live = false; };
  }, [on]);
  return index;
}

/** For tests: forget the games read so far. */
export function forgetSessions(): void { SESSIONS.clear(); RESULTS = null; }

/** How a game read directly ended: its winner if the state names one, else its status. */
function sessionVerdict(s: Session): string {
  const winner = typeof s.state?.winner === "string" ? s.state.winner : null;
  return winner ? verdict({ winner, outcome_type: null, termination: null }) : s.status;
}

/** The moment a record is: a post's first lines, a game and how it ended; any other record by its kind. */
export function useMomentWords(ref: string, results?: Map<string, GameResult>, postChars = 90): MomentWords {
  const { kind, id } = parseRef(ref);
  const post = usePostBrief(kind === "post" ? id : null);
  const shared = useResultsIndex(!results && kind === "session");
  const known = kind === "session" ? (results ?? shared).get(id) : undefined;
  const read = useSession(kind === "session" && !known ? id : null);
  if (kind === "post") {
    const text = post ? clip(plainMarkdown(post.text ?? ""), postChars) : "";
    return { head: text || "a post", kind: kindChip(kind), where: post?.label || "a post" };
  }
  if (kind === "session") {
    if (known) return { head: `${gameTitle(known.module_type)} table`, kind: kindChip(kind), where: `${gameTitle(known.module_type)}, ${verdict(known)}` };
    if (read) return { head: `${gameTitle(read.module_type)} table`, kind: kindChip(kind), where: `${gameTitle(read.module_type)}, ${sessionVerdict(read)}` };
    return { head: "a game", kind: kindChip(kind), where: "a finished game" };
  }
  return { head: `a ${kind || "record"}`, kind: kindChip(kind), where: ref };
}
