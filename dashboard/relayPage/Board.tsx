import { useEffect, useMemo, useState } from "react";
import type { GameChatMessage, Session, SessionAction } from "../src/api";
import { buildTimeline, playerName } from "../src/arena";
import { saidAt } from "../src/gameTalk";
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
  const last = Math.max(0, timeline.steps.length - 1);
  const live = LIVE.has(session.status);
  // null follows the end of the log (a live game moves on by itself); a number is where the reader put it
  const [pinned, setPinned] = useState<number | null>(null);
  const at = Math.min(pinned ?? last, last);
  const go = (n: number) => { const k = Math.max(0, Math.min(last, n)); setPinned(k >= last && live ? null : k); };
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "ArrowRight") { e.preventDefault(); go(at + 1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); go(at - 1); }
    };
    document.addEventListener("keydown", keys);
    return () => document.removeEventListener("keydown", keys);
  });
  const frame = timeline.frameAt(at);
  const step = timeline.steps[at];
  const name = (id: string) => playerName(id, undefined, 24);
  const spoken = said.get(at) ?? [];
  return (
    <div className="pb" data-kind={timeline.kind}>
      <div className="pb-stage">
        <ArenaFrame frame={frame} book={undefined} part="all" />
      </div>
      <div className="pb-bar" role="toolbar" aria-label="Step through the game">
        <button type="button" onClick={() => go(at - 1)} disabled={at <= 0}>&lsaquo; back</button>
        <input type="range" min={0} max={last} value={at} aria-label="Step" onChange={(e) => go(Number(e.target.value))} />
        <button type="button" onClick={() => go(at + 1)} disabled={at >= last}>next &rsaquo;</button>
        <span className="pb-count" role="status">step {at} of {last}{live && pinned === null ? " · following live" : ""}</span>
        {live && pinned !== null ? <button type="button" onClick={() => setPinned(null)}>jump to latest</button> : null}
      </div>
      <p className="pb-step">{step?.agent ? `${name(step.agent)} ` : ""}{step?.label}</p>
      {spoken.length ? (
        <blockquote className="pb-said">
          {spoken.map((m) => <p key={m.message_id}><b>{name(m.agent_id)}</b>: {m.content}</p>)}
        </blockquote>
      ) : null}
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

