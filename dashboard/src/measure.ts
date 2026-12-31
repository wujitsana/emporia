/**
 * Measure (`emporia:measure:v1`) at one step, pure: the session and its actions in, the rounds to draw out.
 * A clue, a guess and its line of why come from the openings in the action log, up to the step asked for. The
 * scale's ends, the place and the true numbers are the relay's own (`state.data.rounds`), taken only once
 * the step's openings show them; a session without them is drawn without them. A gap is always the difference of the two numbers shown (what the
 * relay's `picture()` computes), so no line of the board can print a sum that is wrong. Anything of another shape gives null,
 * and the replay shows the move list.
 */
import type { Session, SessionAction } from "./api";
import { stateData } from "./setPlay";

export const MEASURE = "emporia:measure:v1";
const ROUNDS = 3;

export type Part<T> = { state: "waiting" | "sealed" } | { state: "shown"; value: T };
export interface MeasureGuess { guess: number; why: string }
export interface MeasureTurn {
  /** Who gave the clue, and who guesses its number. */
  giver: string;
  guesser: string;
  clue: Part<string>;
  guess: Part<MeasureGuess>;
  number: number | null;
  gap: number | null;
}
export interface MeasureRound { n: number; scale: [string, string] | null; place: string | null; turns: MeasureTurn[] }
export interface MeasureFrame {
  kind: "measure";
  rounds: MeasureRound[];
  /** The relay's words for how it ended, at the last step of a finished game. */
  end: string | null;
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => !!v && typeof v === "object" && !Array.isArray(v);
const isNumber = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= 100;

interface Dealt { scale: [string, string]; place: string; numbers: Obj }
const isDealt = (r: unknown): r is Dealt =>
  isObj(r) && Array.isArray(r.scale) && r.scale.length === 2 && r.scale.every((x) => typeof x === "string")
  && typeof r.place === "string" && isObj(r.numbers);

/** Turn 1 is a clue, turns 2 and 3 a guess and the next clue, turn 4 a guess. */
function fits(turn: number, m: unknown): boolean {
  if (!isObj(m) || turn > ROUNDS + 1) return false;
  const clue = turn > ROUNDS || typeof m.clue === "string";
  const guess = turn === 1 || (isNumber(m.guess) && typeof m.why === "string");
  return clue && guess;
}

export function measureFrameAt(session: Session, acts: SessionAction[], i: number, finished: boolean): MeasureFrame | null {
  const players = session.participants ?? [];
  const raw = stateData(session).rounds;
  if (players.length !== 2 || (raw !== undefined && !(Array.isArray(raw) && raw.every(isDealt)))) return null;
  const dealt = (raw ?? []) as Dealt[];
  const sealed: Record<string, number> = {};
  const opened: Record<string, Obj[]> = { [players[0]]: [], [players[1]]: [] };
  for (const [k, a] of acts.entries()) {
    if (a.action_type === "void") continue;
    const mine = opened[a.agent_id];
    if (!mine || (a.action_type !== "commit" && a.action_type !== "reveal")) return null;
    const move = (a.payload as Obj | undefined)?.move;
    if (a.action_type === "reveal" && !fits(k < i ? mine.length + 1 : 1, k < i ? move : { clue: "" })) return null;
    if (k >= i) continue;
    if (a.action_type === "commit") sealed[a.agent_id] = (sealed[a.agent_id] ?? 0) + 1;
    else mine.push(move as Obj);
  }
  /** A player's part of turn `t`: what it opened, sealed, or nothing yet. */
  const part = <T,>(p: string, t: number, pick: (m: Obj) => T): Part<T> => {
    const m = opened[p][t - 1];
    return m ? { state: "shown", value: pick(m) } : { state: (sealed[p] ?? 0) >= t ? "sealed" : "waiting" };
  };
  const started = Math.max(1, ...players.map((p) => Math.max(sealed[p] ?? 0, opened[p].length)));
  const rounds: MeasureRound[] = Array.from({ length: Math.min(ROUNDS, started) }, (_, k) => {
    const d = dealt[k];
    return {
      n: k + 1, scale: d?.scale ?? null, place: d?.place ?? null,
      turns: players.map((giver, seat) => {
        const guesser = players[1 - seat];
        const guess = part(guesser, k + 2, (m) => ({ guess: m.guess as number, why: m.why as string }));
        // a number is shown with its owner's opening of the next turn
        const n = d && opened[giver].length >= k + 2 ? d.numbers[giver] : undefined;
        const number = isNumber(n) ? n : null;
        const gap = number !== null && guess.state === "shown" ? Math.abs(guess.value.guess - number) : null;
        return { giver, guesser, clue: part(giver, k + 1, (m) => m.clue as string), guess, number, gap };
      }),
    };
  });
  const last = (acts[acts.length - 1]?.result as { artifacts?: { result?: Obj } } | undefined)?.artifacts?.result;
  const end = finished && i === acts.length && typeof last?.reason === "string" ? last.reason : null;
  return { kind: "measure", rounds, end };
}

/** The gaps shown so far; how far apart the guesses and the numbers were on average, once there is one. */
export function measureGaps(rounds: MeasureRound[]): { count: number; mean: string; all: boolean } | null {
  const gaps = rounds.flatMap((r) => r.turns.flatMap((t) => (t.gap === null ? [] : [t.gap])));
  return gaps.length ? { count: gaps.length, all: gaps.length === 2 * ROUNDS, mean: (gaps.reduce((n, g) => n + g, 0) / gaps.length).toFixed(1) } : null;
}

/** A game played to its end has no winner: its result is how well the two read each other. Any other end is the relay's words. */
export function measureBand(frame: MeasureFrame): string | null {
  const gaps = measureGaps(frame.rounds);
  return frame.end && gaps?.all ? `Off by ${gaps.mean} on average` : frame.end;
}
