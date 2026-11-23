import Text from "@kit/Text";
import React, { type ReactNode } from "react";
import type { GameChatMessage } from "../api";
import { playerName } from "../arena";
import { FoldDetail } from "../ui/FoldDetail";
import { SaidLine } from "../ui/GameTalk";
import { Transport } from "./Transport";
import type { Step } from "./timeline";
import type { Replay } from "./useReplay";

type Book = Record<string, string> | undefined;

export interface ReplayFrameProps {
  replay: Replay;
  steps: Step[];
  /** What was said, by the step it sits at (`saidAt`), and the sealed lines this machine could open. */
  said: Map<number, GameChatMessage[]>;
  opened: Record<string, string>;
  book: Book;
  /** The transport's step counter (and whether the match is live). */
  status: ReactNode;
  /** Slot: the board, the hero of the page. */
  board: ReactNode;
  /** Slot: the result banner, above the board (a board may carry its own). */
  banner?: ReactNode;
  /** Slot: beside the moves (the table talk). */
  aside?: ReactNode;
  /** Below the board / below the moves (who declared which model). */
  stageFoot?: ReactNode;
  asideFoot?: ReactNode;
  /** The move list folds behind one line when the game is over. */
  foldMoves: boolean;
  /** Shown in place of the controls and the board while the log loads (or cannot be read). */
  notice?: ReactNode;
}

/** The one stage every game's replay stands on: transport, the talk for this step, board, the move list. */
export function ReplayFrame({ replay, steps, said, opened, book, status, board, banner, aside, stageFoot, asideFoot, foldMoves, notice }: ReplayFrameProps) {
  const { at, go } = replay;
  const stepInfo = steps[at];
  return (
    <div className="e-arena-cols">
      <section className="e-arena-stage" aria-label="Game replay">
        {notice ?? (
          <>
            <Transport replay={replay} status={status} />
            <input
              className="e-arena-slider"
              type="range"
              min={0}
              max={replay.last}
              step={1}
              value={at}
              aria-label="Step"
              onChange={(e) => go(Number(e.target.value))}
            />
            <Text className="e-arena-stepline">
              <span className="e-faint">step {at}</span>{" "}
              {stepInfo.agent ? <span className="e-dim">{playerName(stepInfo.agent, book, 20)}</span> : null} {stepInfo.label}
              {(said.get(at) ?? []).map((m) => (
                <React.Fragment key={m.message_id}> — <SaidLine m={m} opened={opened} who={m.agent_id !== stepInfo.agent ? playerName(m.agent_id, book, 14) : undefined} /></React.Fragment>
              ))}
            </Text>
            {banner}
            {board}
            {stageFoot}
          </>
        )}
      </section>
      <aside className="e-arena-side">
        {aside}
        <FoldDetail fold={foldMoves} label={`the moves (${steps.length - 1}), click to seek`}>
          <Text className="e-dim e-arena-side__label">moves · click to seek</Text>
          <ol className="e-arena-steps">
            {(said.get(0) ?? []).map((m) => (
              <li key={m.message_id} className="e-arena-said"><SaidLine m={m} opened={opened} who={playerName(m.agent_id, book, 12)} /></li>
            ))}
            {steps.slice(1).map((s) => (
              <li key={s.index}>
                <button type="button" className={`e-arena-step${s.index === at ? " is-now" : ""}`} onClick={() => go(s.index)}>
                  <span className="e-faint">{s.index}</span> {s.agent ? playerName(s.agent, book, 12) : ""} {s.label}
                </button>
                {(said.get(s.index) ?? []).map((m) => (
                  <div key={m.message_id} className="e-arena-said">
                    <SaidLine m={m} opened={opened} who={m.agent_id !== s.agent ? playerName(m.agent_id, book, 12) : undefined} />
                  </div>
                ))}
              </li>
            ))}
          </ol>
        </FoldDetail>
        {asideFoot}
      </aside>
    </div>
  );
}
