import { STARTING_FEN } from "../fen";
import { buildChessReplay, chessSides } from "../chessReplay";
import type { Session, SessionAction } from "../api";
import type { Frame, Step, Timeline } from "./timeline";

export interface ChessTimeline extends Timeline {
  kind: "chess";
  /** False when the log holds no legal move to show (the board stays where it was). */
  playable: boolean;
}

/**
 * A chess game as a Timeline: step 0 is the position the game began from, step i the position after the
 * i-th move; each frame is `{ kind: "chess", fen }`. Positions come from `buildChessReplay`, so a move the
 * rules reject falls back to the relay's own board, exactly as the old panel did.
 */
export function chessTimeline(session: Session, actions: SessionAction[] | null | undefined): ChessTimeline {
  const state = session.state as { board_fen?: string; start_fen?: string } | undefined;
  const built = buildChessReplay(actions ?? [], state?.board_fen, state?.start_fen);
  const { white, black } = chessSides(session);
  const steps: Step[] = built.fens.map((_, i) => i === 0
    ? { index: 0, actionId: null, agent: null, type: "start", label: "the table before the first move" }
    : { index: i, actionId: null, agent: built.moveAgents[i - 1] ?? null, type: "move", label: built.sans[i - 1] ?? `ply ${i}` });
  const frameAt = (raw: number): Frame => ({
    kind: "chess",
    fen: built.fens[Math.max(0, Math.min(steps.length - 1, raw))] ?? STARTING_FEN,
  });
  return { kind: "chess", players: [white, black], steps, finished: session.status === "completed", moments: [], playable: built.playable, frameAt };
}
