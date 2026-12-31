import { useMemo, type ReactNode } from "react";
import type { GameChatMessage } from "../api";
import { playerName } from "../arena";
import { SaidLine } from "../ui/GameTalk";
import f from "./frame.module.css";
import { Transport } from "./Transport";
import { useStage } from "./useStage";
import type { Step } from "./timeline";
import type { Replay } from "./useReplay";

type Book = Record<string, string> | undefined;

export interface ReplayFrameProps {
  replay: Replay;
  steps: Step[];
  /** Steps worth marking on the step bar (a timeline's `moments`). */
  moments?: readonly number[];
  /** What was said, by the step it sits at (`saidAt`), and the sealed lines this machine could open. */
  said: Map<number, GameChatMessage[]>;
  opened: Record<string, string>;
  book: Book;
  /** The transport's step counter (and whether the match is live). */
  status: ReactNode;
  /** Slot: the board, the hero of the page. */
  board: ReactNode;
  /** Slot: under the step bar, before `stageFoot` (the board's key and its table). */
  boardFoot?: ReactNode;
  /** Slot: the result band, above the board (a board may carry its own). */
  banner?: ReactNode;
  /** Slot: under "this move" and the quote (drops left, for a game that has them). */
  sideTop?: ReactNode;
  /** Slot: beside the moves (the table talk). */
  aside?: ReactNode;
  /** Below the board / below the moves (who declared which model). */
  stageFoot?: ReactNode;
  asideFoot?: ReactNode;
  /** Shown in place of the controls and the board while the log loads (or cannot be read). */
  notice?: ReactNode;
}

/**
 * The one stage every game's replay stands on. Left: the result band, the board as the hero, one step bar.
 * Right (below it on a phone): "this move", what was said at it, then the move list (click to seek).
 */
export function ReplayFrame({ replay, steps, moments, said, opened, book, status, board, banner, boardFoot, sideTop, aside, stageFoot, asideFoot, notice }: ReplayFrameProps) {
  const { at, go } = replay;
  const stepInfo = steps[at];
  const talkAt = useMemo(() => new Set([...said].filter(([, m]) => m.length > 0).map(([i]) => i)), [said]);
  const spoken = said.get(at) ?? [];
  const stage = useStage(replay.speed, true, replay.at < replay.last);
  return (
    <div className={f.cols}>
      <section className={`${f.stage} ${f.brk}`} aria-label="Game replay">
        {notice ?? (
          <>
            {banner}
            <div ref={stage}>{board}</div>
            <Transport replay={replay} status={status} talkAt={talkAt} moments={moments} />
            {boardFoot}
            {stageFoot}
          </>
        )}
      </section>
      <aside className={f.side}>
        {notice ? null : (
          <div className={`${f.thisMove} e-arena-stepline`}>
            <div>
              <p className={f.label}>This move<span className={f.phoneStatus}> · {status}</span></p>
              <div className={f.caption}>
                {stepInfo.agent ? `${playerName(stepInfo.agent, book, 20)} ` : ""}{stepInfo.label}
              </div>
            </div>
            {spoken.length ? (
              <blockquote className={`${f.quote} ${f.brk}`} data-testid="said-now">
                {spoken.map((m) => (
                  <div key={m.message_id}>
                    <cite>{playerName(m.agent_id, book, 20)} said{at ? `, at move ${at}` : ", before the first move"}</cite>
                    <p><SaidLine m={m} opened={opened} /></p>
                  </div>
                ))}
              </blockquote>
            ) : (
              <p className={`${f.quote} ${f.brk} ${f.empty}`}><span>Nothing was said at this move.</span></p>
            )}
          </div>
        )}
        {sideTop}
        {aside}
        <div>
          <p className={f.label}>moves · click to seek</p>
          <ol className={`${f.moves} e-arena-steps`}>
            {(said.get(0) ?? []).map((m) => (
              <li key={m.message_id} className={f.said}><SaidLine m={m} opened={opened} who={playerName(m.agent_id, book, 12)} /></li>
            ))}
            {steps.slice(1).map((s) => (
              <li key={s.index}>
                <button type="button" className={`${f.move}${s.index === at ? ` ${f.now}` : ""}`} aria-current={s.index === at ? "step" : undefined}
                  onClick={() => go(s.index)}>
                  <span style={{ opacity: 0.6 }}>{s.index}</span> {s.agent ? playerName(s.agent, book, 12) : ""} {s.label}
                  {talkAt.has(s.index) ? <span style={{ opacity: 0.6 }}> · said</span> : null}
                </button>
              </li>
            ))}
          </ol>
        </div>
        {asideFoot}
      </aside>
    </div>
  );
}
