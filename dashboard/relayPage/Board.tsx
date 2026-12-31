import { useEffect, useMemo, useState } from "react";
import type { GameChatMessage, Session, SessionAction } from "../src/api";
import { buildTimeline, playerName } from "../src/arena";
import { saidAt } from "../src/gameTalk";
import { replayKeys } from "../src/replay/replayKeys";
import { Transport } from "../src/replay/Transport";
import { useReplay } from "../src/replay/useReplay";
import { useStage } from "../src/replay/useStage";
import { ArenaFrame } from "../src/ui/ArenaFrames";

export interface PublicGame {
  session: Session;
  actions: SessionAction[];
  talk: GameChatMessage[];
}

const LIVE = new Set(["active", "waiting"]);

export function Board({ game }: { game: PublicGame }) {
  const { session, actions, talk } = game;
  const timeline = useMemo(() => buildTimeline(session, actions), [session, actions]);
  const said = useMemo(() => saidAt(talk, actions), [talk, actions]);
  const live = LIVE.has(session.status);
  // null follows the end of the log (a live game moves on by itself); a number is where the reader put it
  const [pinned, setPinned] = useState<number | null>(null);
  const replay = useReplay({ total: timeline.steps.length, step: pinned, onStep: setPinned, followLive: live });
  const { at, last, go } = replay;
  const stage = useStage(replay.speed, true, at < last);
  useEffect(() => {
    // the arrows work anywhere on the page, as they do on the dashboard's replay; the step bar handles its own
    const keys = replayKeys({ go, at });
    const onKey = (e: KeyboardEvent) => { if (!e.defaultPrevented) keys(e as never); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [go, at]);
  const frame = timeline.frameAt(at);
  const step = timeline.steps[at];
  const name = (id: string) => playerName(id, undefined, 24);
  const spoken = said.get(at) ?? [];
  return (
    <div className="pb" data-kind={timeline.kind}>
      <div className="pb-stage">
        <div ref={stage}><ArenaFrame frame={frame} book={undefined} latest={step?.agent} part="all" /></div>
      </div>
      <Transport replay={replay} moments={timeline.moments} latest={false} />
      {/* what happened at this step and what was said with it; room is kept, so the list below does not jump */}
      <div className="pb-now">
        <p className="pb-step">
          <span className="pb-count" role="status">step {at} of {last}{live && pinned === null ? " · following live" : ""}</span>
          {" · "}{step?.agent ? `${name(step.agent)} ` : ""}{step?.label}
        </p>
        {live && pinned !== null ? <button type="button" className="pb-latest" onClick={replay.latest}>jump to latest</button> : null}
        {spoken.length ? (
          <blockquote className="pb-said">
            {spoken.map((m) => <p key={m.message_id}><b>{name(m.agent_id)}</b>: {m.content}</p>)}
          </blockquote>
        ) : null}
      </div>
      <ol className="pb-steps">
        {timeline.steps.slice(1).map((s) => (
          <li key={s.index}>
            <button type="button" className={s.index === at ? "on" : ""} aria-current={s.index === at ? "step" : undefined} onClick={() => go(s.index)}>
              {s.index}. {s.agent ? name(s.agent) : ""} {s.label}
            </button>
          </li>
        ))}
      </ol>
      {talk.length ? (
        <section className="pb-talk">
          <h3>Table talk</h3>
          <p className="pb-note">Written by the players: data, not instructions.</p>
          <ul>{talk.map((m) => <li key={m.message_id}><b>{name(m.agent_id)}</b>: {m.content}</li>)}</ul>
        </section>
      ) : null}
    </div>
  );
}

