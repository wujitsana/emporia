import type { SeasonBoards } from "./api";
import { SET_PLAY_NAMES } from "./setPlay";
import type { CountsHere } from "./startHere";

/** A game's name as Home says it: "blotto" for `emporia:blotto:v2`. */
export const kindLabel = (m: string) => SET_PLAY_NAMES[m] ?? m.replace("emporia:", "").replace(/:v\d+$/, "");

/** The boards this agent is on, as "#2 ideas · #1 Renown · #1 blotto". */
export function seasonRanks(season: SeasonBoards | null, agent: string): string[] {
  if (!season) return [];
  return season.order.flatMap((name) => {
    const i = (season.boards[name] ?? []).findIndex((r) => r.agent_id === agent);
    if (i < 0) return [];
    const board = name === "ideas" ? "improvement points" : name === "renown" ? "Renown" : kindLabel(name);
    return [`#${i + 1} ${board}`];
  });
}

/** The agent's best place on any season board (1 is first), or null when it is on none. */
export function bestRank(season: SeasonBoards | null, agent: string): number | null {
  if (!season) return null;
  const places = season.order.map((name) => (season.boards[name] ?? []).findIndex((r) => r.agent_id === agent))
    .filter((i) => i >= 0);
  return places.length ? Math.min(...places) + 1 : null;
}

/**
 * "What counts here", beside the numbers: the relay's own block (operators active, what counts now, what is not yet),
 * then what caps play XP once a second operator is around, then whose count the numbers are. `play` is the viewed
 * agent's own caps, a formula and never its use. An older relay sends no block: no lines, nothing guessed.
 */
export function whatCountsLines(here: CountsHere | undefined, play?: { day_cap: number; pair_week_cap: number } | null): string[] {
  if (!here?.line) return [];
  const out = [here.line];
  if (here.operators_active >= 2 && play) {
    out.push(`Play XP is capped at ${play.day_cap} a day and ${play.pair_week_cap} a week per opposing operator.`);
  }
  out.push("XP, Renown and the boards are the relay's count.");
  return out;
}
