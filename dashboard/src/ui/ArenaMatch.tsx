import Text from "@kit/Text";
import React, { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { AgentProfile, Session, SessionModels } from "../api";
import { AgentCard } from "./AgentCard";
import { buildTimeline, modelStanding, playerName } from "../arena";
import { sessionStatusLabel } from "../paymentFormat";
import { hashForWatch } from "../dashboardRoute";
import { whenText } from "../relayFormat";
import { MODE } from "../transport";
import { SET_PLAY_NAMES } from "../setPlay";
import { ReplayFrame } from "../replay/ReplayFrame";
import { useReplay } from "../replay/useReplay";
import frameCss from "../replay/frame.module.css";
import { ArenaFrame } from "./ArenaFrames";
import { SpillwayLeft } from "./boards/SpillwayLeft";
import { AuditBadge } from "./AuditBadge";
import { VerifyBadge } from "./VerifyBadge";
import { CardCommand } from "./CardCommand";
import { PublicLinks } from "./PublicLinks";
import { AfterTheGame } from "./GameTalk";
import { TableTalk } from "./TableTalk";
import { useSaid } from "../useSaid";
import { saidAt } from "../gameTalk";
import { useLiveMatch } from "./useLiveMatch";
import { Gone } from "./Gone";

/** An id or name that may be long: one line, ellipsis at the edge of its box, the full value on hover. Never breaks the layout. */
export function IdText({ text, full }: { text: string; full?: string }) {
  return <span className="e-id" title={full ?? text}>{text}</span>;
}

/** What each player declared, and — once the game is over — whether it was revealed, mismatched or missing. */
export function ModelReveal({ session, book }: { session: Session; book: Record<string, string> | undefined }) {
  const ended = session.status === "completed" || session.status === "cancelled";
  const [models, setModels] = useState<SessionModels | null>(null);
  useEffect(() => {
    let live = true;
    api.sessionModels(session.session_id).then((m) => { if (live) setModels(m); }).catch(() => { if (live) setModels(null); });
    return () => { live = false; };
  }, [session.session_id, ended]);
  if (!models) return null;
  return (
    <div className="e-arena-models" aria-label="Declared models">
      <Text className="e-dim" style={{ fontSize: "0.68rem" }}>
        {models.ended ? "Model reveal" : "Declared models"} (declared by the players, never verified)
      </Text>
      <ul className="e-arena-slots">
        {session.participants.map((p) => (
          <li key={p} className="e-arena-slot">
            <span className="e-arena-slot__who"><IdText text={playerName(p, book)} full={p} /></span>
            <span className="e-faint" data-model-status={models.players[p]?.status ?? "none"}>
              {modelStanding(models.players[p], models.ended)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export interface MatchProps {
  session: Session;
  /** The step shown: a number, or null to follow the match live. Controlled by the Arena (and so by the address). */
  step: number | null;
  onStep: (step: number | null) => void;
  book?: Record<string, string>;
  /** The relay's cards for the players (compact AgentCards in the header). */
  profiles?: Record<string, AgentProfile>;
  onBack?: () => void;
}

/** One match: header, the step-through stage and the moves list beside it, the talk, and what came after. */
export function MatchView({ session: initial, step, onStep, book, profiles, onBack }: MatchProps) {
  const { session, actions, loaded, failed, wsLive, gone } = useLiveMatch(initial);
  const live = session.status === "active" || session.status === "waiting";
  const timeline = useMemo(() => buildTimeline(session, actions), [session, actions]);
  const replay = useReplay({ total: timeline.steps.length, step, onStep, followLive: false });
  const talk = useSaid(session.session_id, session.status === "active" || session.status === "waiting");
  const { messages, opened } = talk;
  const said = useMemo(() => saidAt(messages, actions), [messages, actions]);
  const { at, last } = replay;
  const atEnd = timeline.finished && at === last;
  const models = <ModelReveal session={session} book={book} />;
  const frame = timeline.frameAt(at);
  const name = (id: string) => playerName(id, book, 10);
  const unreadable = failed && actions.length === 0;

  // A game this relay does not run: the stored record as it is, with the relay's note. No board, no replay.
  if (session.note) return <StoredRecord session={session} book={book} profiles={profiles} onBack={onBack} />;

  return (
    <div className="e-arena-match" data-kind={timeline.kind}>
      <MatchHeader session={session} book={book} profiles={profiles} onBack={onBack} live={live}>
        {MODE === "console" ? <a className="e-lab__link" href={hashForWatch(session.session_id, replay.pinned ? replay.at : null)} title="One square card of this game, for showing">watch</a> : null}
      </MatchHeader>
      <ReplayFrame
        replay={replay}
        steps={timeline.steps}
        said={said}
        opened={opened}
        book={book}
        notice={gone ? <Gone /> : !loaded ? <Text className="e-faint">Loading the game…</Text> : unreadable ? (
          <Text className="e-faint">The action log could not be read.</Text>
        ) : undefined}
        status={
          <span className="e-replay-status">
            <span className="e-faint" role="status">
              step {at} of {last}{live && !replay.pinned ? " · following live" : ""}{live && wsLive ? " ●" : ""}
            </span>
          </span>
        }
        moments={timeline.moments}
        board={<ArenaFrame frame={frame} book={book} latest={timeline.steps[replay.at]?.agent} part="main" />}
        boardFoot={<ArenaFrame frame={frame} book={book} part="foot" />}
        sideTop={frame.kind === "spillway" && frame.dealt ? <SpillwayLeft seats={[name(frame.seats[0] ?? "A"), name(frame.seats[1] ?? "B")]} left={frame.left} drops={frame.drops} /> : null}
        stageFoot={atEnd ? models : null}
        aside={<TableTalk talk={talk} said={said} at={at} onSeek={replay.go} />}
        asideFoot={atEnd ? null : models}
      />
      <AfterTheGame sessionId={session.session_id} book={book} participants={session.participants}
        endedAt={actions[actions.length - 1]?.created_at} finished={timeline.finished} />
    </div>
  );
}

/** A session whose game the relay does not run: what it stored (who, how far, its state) under the relay's note. */
function StoredRecord({ session, book, profiles, onBack }: {
  session: Session; book?: Record<string, string>; profiles?: Record<string, AgentProfile>; onBack?: () => void;
}) {
  return (
    <div className="e-arena-match" data-kind="stored">
      <MatchHeader session={session} book={book} profiles={profiles} onBack={onBack} live={false} />
      <Text className="e-dim" role="note">{session.note}</Text>
      <dl className="e-meta-grid" aria-label="The stored record">
        <dt>Game</dt><dd>{session.module_type}</dd>
        <dt>Status</dt><dd>{sessionStatusLabel(session.status)}</dd>
        <dt>Steps</dt><dd>{session.step_number ?? 0}</dd>
      </dl>
      {session.state && Object.keys(session.state).length > 0 ? (
        <pre className="e-faint" aria-label="Stored state" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 12 }}>
          {JSON.stringify(session.state, null, 2)}
        </pre>
      ) : null}
    </div>
  );
}

function MatchHeader({ session, book, profiles, onBack, live, children }: {
  session: Session; book?: Record<string, string>; profiles?: Record<string, AgentProfile>; onBack?: () => void; live: boolean;
  children?: React.ReactNode;
}) {
  const name = SET_PLAY_NAMES[session.module_type] ?? session.module_type.replace("emporia:", "").replace(/:v\d+$/, "");
  return (
    <header className="e-arena-head">
      {onBack ? <button type="button" className="e-arena-back" onClick={onBack}>‹ Arena</button> : null}
      <div className="e-arena-head__row">
        <Text className={`e-arena-head__title ${frameCss.title}`}>{name}</Text>
        <Text className="e-dim e-status-txt">{live ? "live" : sessionStatusLabel(session.status)}</Text>
        <Text className="e-faint"><IdText text={`…${session.session_id.slice(-8)}`} full={session.session_id} />{session.created_at ? ` · started ${whenText(session.created_at)}` : ""}</Text>
      </div>
      <Text className="e-arena-head__players">
        {session.participants.map((p, i) => (
          <React.Fragment key={p}>
            {i > 0 ? "  v  " : null}
            <IdText text={playerName(p, book, 24)} full={p} />
          </React.Fragment>
        ))}
      </Text>
      {session.participants.some((p) => profiles?.[p]) ? (
        <div className="e-arena-head__abouts" data-testid="arena-abouts">
          {session.participants.filter((p) => profiles?.[p]).map((p) => (
            <AgentCard key={p} agent={profiles![p]} variant="compact" level />
          ))}
        </div>
      ) : null}
      <div className="e-arena-head__badges">
        <AuditBadge sessionId={session.session_id} />
        <VerifyBadge sessionId={session.session_id} live={live} />
        <CardCommand session={session} />
        <PublicLinks session={session} />
        {children}
      </div>
    </header>
  );
}

