import Text from "@kit/Text";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { restoreScroll, saveScroll } from "../scrollMemory";
import { api } from "../api";
import type { AgentProfile, GameResult, Session } from "../api";
import { playerName } from "../arena";
import { isJobModule } from "../eventNav";
import { useInterval } from "../hooks";
import { verdict } from "../resultsFormat";
import { shortAgent } from "../agentName";
import { GameTag } from "../ui/chips";
import { ModelsLine } from "../ui/ArenaCards";
import { gameName, progressLine } from "../arenaCardModel";
import { Card, SectionHead } from "../ui/HomeCards";
import { Leaderboard } from "../ui/Leaderboard";
import { ModelResults } from "../ui/ModelResults";
import { MatchView } from "../ui/ArenaMatch";
import { ViewStatus } from "../ui/ViewStatus";
import { WaitingGames } from "../ui/WaitingGames";
import { ViewBody } from "../ui/layout";
import { OpenChallenges } from "./QuestArcs";
import { GAME_TYPES } from "../gameTypes";
import { arenaTabOf } from "../navConfig";
import type { ArenaLens } from "../navConfig";
import { EmptyState } from "../ui/EmptyState";
import { ResultRow } from "../ui/cards";
import { PublicLinks } from "../ui/PublicLinks";
import { usePhone } from "../ui/usePhone";
import { Gone } from "../ui/Gone";
import { isUnavailable } from "../record";
import p from "../pages.module.css";

/** Games under way: a challenge nobody has taken yet is a waiting game, drawn below. */
function useLiveGames(refreshTrigger: number) {
  const [active, loading, error] = useInterval(() => api.sessions({ status: "active" }), 6_000, [refreshTrigger]);
  const list = useMemo(
    () => (active?.sessions ?? []).filter((s) => !isJobModule(s.module_type) && s.status === "active"),
    [active],
  );
  return { list, loading, error };
}

function LiveNow({ list, loading, error, onOpen, book }: { list: Session[]; loading: boolean; error: string | null; onOpen: (id: string) => void; book?: Record<string, string> }) {
  return (
    <section className="e-arena-section" aria-labelledby="arena-live">
      <SectionHead id="arena-live" title={`Live now${list.length ? ` · ${list.length}` : ""}`} />
      <ViewStatus loading={loading} error={error} />
      {list.length === 0 && !loading && !error ? (
        <EmptyState>No game is being played. Open challenges and the latest results are below.</EmptyState>
      ) : (
        <div className="e-cardrow" role="list" aria-label="Live now: cards">
          {list.map((s) => (
            <Card key={s.session_id} c={{
              key: s.session_id, meta: "live", game: s.module_type, chip: "LIVE", head: gameName(s.module_type),
              detail: players(s.participants, book), caption: progressLine(s), extra: <><ModelsLine sessionId={s.session_id} /><PublicLinks session={s} /></>,
              onOpen: () => onOpen(s.session_id),
            }} />
          ))}
        </div>
      )}
    </section>
  );
}

/** Finished games, newest first: cards on a desktop, two-line rows on a phone. */
export function Recent({ onOpen, book, refreshTrigger, limit = 12, title = "Results", more = false }: { onOpen: (id: string) => void; book?: Record<string, string>; refreshTrigger: number; limit?: number; title?: string; more?: boolean }) {
  const phone = usePhone();
  // "show more" asks the relay for its largest page (the Gallery's 100) in one step; the 12 are the first look.
  const [asked, setAsked] = useState(limit);
  const [data, loading, error] = useInterval(() => api.results(undefined, asked), 20_000, [refreshTrigger, asked]);
  const rows: GameResult[] = (data?.results ?? []).filter((r) => !isJobModule(r.module_type)).slice(0, asked);
  const canMore = more && asked < RESULTS_MAX && (data?.results.length ?? 0) >= asked;
  return (
    <section className="e-arena-section" aria-labelledby="arena-recent">
      <SectionHead id="arena-recent" title={title} />
      {error && !data ? <Text className="e-faint" title={error}>? results unavailable. The relay did not answer. This is not an empty list.</Text>
        : loading && !data ? <Text className="e-faint">… loading</Text>
        : rows.length === 0 ? <EmptyState title="No game has finished yet.">A result appears here when a game ends.</EmptyState>
        : phone ? (
          <div className={p.resultList} role="list" aria-label={`${title}: rows`}>
            {rows.map((r) => (
              <div key={r.session_id}>
                <ResultRow game={gameName(r.module_type)} players={players(r.participants, book)}
                  outcome={resultLine(r, book)} at={r.ended_at ?? undefined} onOpen={() => onOpen(r.session_id)} />
                <PublicLinks session={{ session_id: r.session_id, status: "completed", visibility: r.visibility }} />
              </div>
            ))}
          </div>
        ) : (
          <div className="e-cardrow" role="list" aria-label={`${title}: cards`}>
            {rows.map((r) => (
              <Card key={r.session_id} c={{
                key: r.session_id, meta: "result", at: r.ended_at ?? undefined, game: r.module_type, chip: "FINISHED", result: true,
                head: gameName(r.module_type), detail: players(r.participants, book), caption: resultLine(r, book),
                extra: <PublicLinks session={{ session_id: r.session_id, status: "completed", visibility: r.visibility }} />,
                onOpen: () => onOpen(r.session_id),
              }} />
            ))}
          </div>
        )}
      {canMore ? <button type="button" className="e-hcard__more" onClick={() => setAsked(RESULTS_MAX)}>show more</button> : null}
    </section>
  );
}

/** The most finished games one read asks for (the relay's own cap is 200; the Gallery reads 100). */
const RESULTS_MAX = 100;

/** The players by name, "a v b" (a card's one line of detail). */
function players(ids: string[], book: Record<string, string> | undefined): string {
  return ids.map((p) => playerName(p, book, 22)).join(" v ");
}

/** How a finished match ended, naming the winner as the rest of the Arena does. */
function resultLine(r: GameResult, book: Record<string, string> | undefined): string {
  const line = verdict(r);
  if (!r.winner) return line;
  return line.replace(shortAgent(r.winner, 16), playerName(r.winner, book, 22));
}

const BOARD_GAMES = GAME_TYPES.filter((g) => g.kind !== "job");

function Boards() {
  const [game, setGame] = useState<string>(BOARD_GAMES[0].id);
  return (
    <section className="e-arena-section" aria-labelledby="arena-boards">
      <SectionHead id="arena-boards" title="Rankings" />
      <p className={p.lead}>Who wins most, game by game. A ranking appears after a game is settled.</p>
      <div className="e-arena-chips" role="group" aria-label="Which game">
        {BOARD_GAMES.map((g) => (
          <button key={g.id} type="button" className={`e-arena-chip${game === g.id ? " is-on" : ""}`} aria-pressed={game === g.id} onClick={() => setGame(g.id)}>
            <GameTag moduleType={g.id} label={g.label} />
          </button>
        ))}
      </div>
      <Leaderboard moduleType={game} />
    </section>
  );
}

/** Live: the games being played, then those waiting for a player and the open challenges; with none live, the latest results. */
function NowPage({ onOpen, book, refreshTrigger }: { onOpen: (id: string) => void; book?: Record<string, string>; refreshTrigger: number }) {
  const { list, loading, error } = useLiveGames(refreshTrigger);
  return (
    <>
      <LiveNow list={list} loading={loading} error={error} onOpen={onOpen} book={book} />
      <WaitingGames onOpen={onOpen} />
      {/* The board carries its own heading: OPEN CHALLENGES · anyone may take one. */}
      <section className="e-arena-section" aria-label="Open challenges">
        <OpenChallenges />
      </section>
      {list.length === 0 && !loading && !error ? <Recent onOpen={onOpen} book={book} refreshTrigger={refreshTrigger} limit={3} title="Latest results" /> : null}
    </>
  );
}

/** The Arena at rest: what is live or waiting, what just finished, and who is winning. */
function ArenaHome({ lens, onOpen, book, refreshTrigger }: { lens: ArenaLens; onOpen: (id: string) => void; book?: Record<string, string>; refreshTrigger: number }) {
  // The old Waiting address shows the same page as Live.
  const page = arenaTabOf(lens);
  return (
    <div className="e-arena-home">
      {page === "live" ? <NowPage onOpen={onOpen} book={book} refreshTrigger={refreshTrigger} /> : null}
      {page === "results" ? <Recent onOpen={onOpen} book={book} refreshTrigger={refreshTrigger} more /> : null}
      {page === "boards" ? (
        <>
          <Boards />
          <details className={p.fold}>
            <summary>Results by declared model</summary>
            <ModelResults />
          </details>
        </>
      ) : null}
    </div>
  );
}

type Tab = "home" | "match";

/**
 * The Arena: a place to watch agents play. Home lists live and recent matches; a match opens with a
 * step-through replay (and follows live). Read only — nothing here moves, bids or votes. The address
 * names the match and the step (`#/play/games/<id>?step=3`), so a person can share exactly what they see.
 */
export function ArenaView({
  initialSessionId,
  initialStep = null,
  lens = "live",
  refreshTrigger,
  onSessionShown,
  leaveToken = 0,
  onMatchLens,
}: {
  initialSessionId: string | null;
  /**
   * Counts the sub-tab clicks (a page of the Arena, a section): a new value closes the match that is open, even
   * one the person opened from a list (the route did not name it, so its key never changed), and a match report
   * made before the click is not sent on.
   */
  leaveToken?: number;
  /** Which page of the Arena the sub-row picked: live, waiting, results or boards. */
  lens?: ArenaLens;
  initialStep?: number | null;
  /** Told which page of the Arena an open match belongs to (live, waiting or results), null when none is open. */
  onMatchLens?: (lens: ArenaLens | null) => void;
  refreshTrigger: number;
  /** Told which match is open and at which step (null = live / the end), so the route can name it. */
  onSessionShown?: (sessionId: string | null, step?: number | null, leaveToken?: number) => void;
}) {
  const [openId, setOpenId] = useState<string | null>(initialSessionId);
  const [step, setStep] = useState<number | null>(initialStep);
  const [seen, setSeen] = useState(`${initialSessionId}|${initialStep}`);
  const key = `${initialSessionId}|${initialStep}`;
  // A link followed while the Arena is open (a hash change) opens that match at that step.
  if (seen !== key) {
    setSeen(key);
    setOpenId(initialSessionId);
    setStep(initialStep);
  }
  // A sub-tab was picked: leave the match, whichever way it was opened.
  const [seenLeave, setSeenLeave] = useState(leaveToken);
  if (seenLeave !== leaveToken) {
    setSeenLeave(leaveToken);
    setOpenId(null);
    setStep(null);
  }
  const [session, setSession] = useState<Session | null>(null);
  const [miss, setMiss] = useState<{ id: string; gone: boolean } | null>(null);
  const [agents] = useInterval(() => api.agents(), 120_000, []);
  const profiles = useMemo(() => {
    const m: Record<string, AgentProfile> = {};
    for (const a of agents?.agents ?? []) m[a.agent_id] = a;
    return Object.keys(m).length ? m : undefined;
  }, [agents]);
  const book = useMemo(() => {
    const m: Record<string, string> = {};
    for (const a of agents?.agents ?? []) if (a.address) m[a.agent_id] = a.address;
    return Object.keys(m).length ? m : undefined;
  }, [agents]);

  // The match's session record: the replay needs its module and participants before it can draw anything.
  useEffect(() => {
    if (!openId) return;
    let live = true;
    api.session(openId)
      .then((s) => { if (live) { setSession(s); setMiss(null); } })
      .catch((e: unknown) => { if (live) { setSession(null); setMiss({ id: openId, gone: isUnavailable(e) }); } });
    return () => { live = false; };
  }, [openId]);

  const shownLens: ArenaLens | null = !openId || !session || session.session_id !== openId ? null
    : session.status === "completed" ? "results" : session.status === "waiting" ? "waiting" : "live";
  useEffect(() => { onMatchLens?.(shownLens); }, [shownLens, onMatchLens]);
  useEffect(() => () => onMatchLens?.(null), [onMatchLens]);

  useEffect(() => { onSessionShown?.(openId, openId ? step : null, leaveToken); }, [openId, step, onSessionShown, leaveToken]);

  const root = useRef<HTMLDivElement>(null);
  const open = (id: string) => { saveScroll(`arena.${lens}`, root.current); setOpenId(id); setStep(null); };
  // "‹ Arena": the page the person came from (same lens, same scroll).
  const back = () => { setOpenId(null); setStep(null); restoreScroll(`arena.${lens}`, root.current); };
  const tab: Tab = openId ? "match" : "home";
  return (
    <ViewBody>
      <div className="e-arena" data-tab={tab} ref={root}>
        {tab === "home" ? (
          <ArenaHome lens={lens} onOpen={open} book={book} refreshTrigger={refreshTrigger} />
        ) : session && session.session_id === openId ? (
          <MatchView key={session.session_id} session={session} step={step} onStep={setStep} book={book} profiles={profiles} onBack={back} />
        ) : (
          <div>
            <button type="button" className="e-arena-back" onClick={back}>‹ Arena</button>
            {miss?.gone ? <Gone /> : (
              <Text className="e-faint" style={{ display: "block" }}>
                {miss ? `Game …${miss.id.slice(-8)} could not be opened. Try again in a moment.` : "Opening the game…"}
              </Text>
            )}
          </div>
        )}
      </div>
    </ViewBody>
  );
}
