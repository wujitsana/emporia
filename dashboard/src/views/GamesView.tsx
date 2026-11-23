import Divider from "@kit/Divider";
import Indent from "@kit/Indent";
import RowSpaceBetween from "@kit/RowSpaceBetween";
import SidebarLayout from "@kit/SidebarLayout";
import Text from "@kit/Text";
import React, { useEffect } from "react";
import { api, looksLikeEncryptedEnvelope } from "../api";
import type { Session, SessionAction } from "../api";
import { FlatRailItem } from "../ui/FlatRailItem";
import { SegmentTabs } from "../ui/SegmentTabs";
import { VIEWER_ID } from "../relayEnv";
import {
  chessSessionPlayable,
  chessSides,
  shortAgent,
} from "../chessReplay";
import { resolveDeepLinkedSession, shouldShowDeliveryActions } from "../sessionSelect";
import { ViewStatus } from "../ui/ViewStatus";
import { ViewBody } from "../ui/layout";
import { isJobModule } from "../eventNav";
import { AuditBadge } from "../ui/AuditBadge";
import { McpCommandHint } from "../ui/McpCommandHint";
import { useInterval } from "../hooks";
import { OpenChallenges } from "./QuestArcs";
import { sessionStatusLabel } from "../paymentFormat";
import { whenText } from "../relayFormat";
import { Leaderboard } from "../ui/Leaderboard";
import { ModelResults } from "../ui/ModelResults";
import { GameResults } from "../ui/GameResults";
import { SaidLine } from "../ui/GameTalk";
import { useSaid } from "../useSaid";
import { saidAt } from "../gameTalk";
import { VerifyBadge } from "../ui/VerifyBadge";
import { SessionMoney } from "../ui/SessionMoney";
import { PurchaseConversation } from "../ui/PurchaseConversation";
import { openSealed, sealedItems } from "../sealedSession";
import { SET_PLAYS, gameBase, isSetPlay, isTablePlay, phaseLine, setPlayView } from "../setPlay";
import { sessionMatches, type SessionSection } from "../sessionSelect";
import { Ladder } from "./GamifyView";
import { AskAgent } from "../chat/AskAgent";
import { gamePrompt } from "../chat/askPrompts";
import { PixelBadge } from "../badges";
import { GAME_TYPES, NEW_GAME_IDS } from "../gameTypes";


/** The filter chips a section offers; "" is the section's default (set plays / all deals). */
function filtersFor(section: SessionSection): { id: string; label: string }[] {
  const games = GAME_TYPES.filter((g) => g.kind !== "job");
  return section === "games"
    ? [...games.filter((g) => NEW_GAME_IDS.includes(g.id)), { id: "", label: "set plays" }, ...games.filter((g) => !NEW_GAME_IDS.includes(g.id))]
    : [{ id: "", label: "all deals" }, ...GAME_TYPES.filter((g) => g.kind === "job")];
}

const ACTION_ICONS: Record<string, string> = {
  move: "♟",
  accept: "✓",
  deliver: "⬆",
  confirm: "✔",
  dispute: "✗",
  submit: "⬆",
  commit: "■",
  reveal: "◆",
  review: "✎",
  reject: "✗",
  complete: "★",
};

function actionSummary(a: SessionAction, opened: Record<string, string> = {}): string {
  // P149: a private session's sealed text — opened on this machine, or 🔒.
  const p: Record<string, unknown> = { ...(a.payload ?? {}) };
  for (const [k, v] of Object.entries(p)) {
    if (typeof v === "string" && looksLikeEncryptedEnvelope(v)) {
      p[k] = opened[`${a.action_id}:${k}`] !== undefined ? opened[`${a.action_id}:${k}`] : "sealed to the players";
    }
  }
  if (p.deliverable) return String(p.deliverable).slice(0, 120);
  if (p.finding) return String(p.finding).slice(0, 120);
  if (p.comment) return String(p.comment).slice(0, 120);
  if (p.review) return String(p.review).slice(0, 120);
  if (p.reason) return String(p.reason).slice(0, 120);
  // P143: commit-reveal moves read as what they are.
  if (a.action_type === "commit") return "committed a hidden move";
  if (a.action_type === "reveal") return `revealed: ${JSON.stringify(p.move)}`;
  if (p.uci || p.move) return `move: ${p.uci ?? p.move}`;
  const keys = Object.keys(p);
  if (keys.length === 0) return "";
  return `${keys[0]}: ${String(p[keys[0]]).slice(0, 80)}`;
}

function outcomeLabel(result: SessionAction["result"]): string | null {
  if (!result) return null;
  if (!result.success) return "failed";
  const outcome = (result as any).outcome;
  if (outcome?.winner) return `winner: ${outcome.winner}`;
  // A game's verdict rides in artifacts.result; only a service has a delivery.
  const verdict = (result.artifacts as { result?: { winner?: string | null; outcome_type?: string } } | undefined)?.result;
  if (verdict) return verdict.winner ? `winner: ${verdict.winner}` : verdict.outcome_type ?? "ended";
  if (result.artifacts) return "✓ delivered";
  return null;
}

export function NonChessSessionPanel({ session }: { session: Session }) {
  const [actions, setActions] = React.useState<SessionAction[]>([]);
  const [loading, setLoading] = React.useState(true);
  // A different session starts loading again (compared while rendering).
  const [loadedSessionId, setLoadedSessionId] = React.useState(session.session_id);
  if (loadedSessionId !== session.session_id) {
    setLoadedSessionId(session.session_id);
    setLoading(true);
  }

  const moduleKind = session.module_type.replace("emporia:", "").replace(/:v\d$/, "");
  const showDelivery = shouldShowDeliveryActions(session, VIEWER_ID);

  const talk = useSaid(session.session_id, session.status === "active" || session.status === "waiting");
  const said = React.useMemo(() => saidAt(talk.messages, actions), [talk.messages, actions]);
  const [opened, setOpened] = React.useState<Record<string, string>>({});
  useEffect(() => {
    api.sessionActions(session.session_id)
      .then((r) => {
        setActions(r.actions);
        const items = sealedItems(r.actions.map((a) => ({ id: a.action_id, payload: a.payload })));
        openSealed(session.session_id, items).then(setOpened).catch(() => setOpened({}));
      })
      .catch(() => setActions([]))
      .finally(() => setLoading(false));
  }, [session.session_id]);

  return (
    <Indent>
      <br />
      <RowSpaceBetween>
        <div>
          <Text style={{ fontSize: 12, fontFamily: "var(--font-family-mono)" }}>
            …{session.session_id.slice(-16)}
          </Text>
          <br />
          <Text className="e-dim">
            {session.participants.join(" · ")}
          </Text>
        </div>
        <div style={{ textAlign: "right" }}>
          <Text className="e-dim e-status-txt">{sessionStatusLabel(session.status)}</Text>
          <br />
          <Text className="e-faint">{moduleKind} · {session.step_number} steps</Text>
          {session.created_at && (<><br /><Text className="e-faint">started {whenText(session.created_at)}</Text></>)}
          <br />
          <AuditBadge sessionId={session.session_id} />
          <br />
          <VerifyBadge sessionId={session.session_id} live={session.status === "active"} />
          <br />
          <SessionMoney session={session} />
        </div>
      </RowSpaceBetween>
      <br />
      <Divider />
      <br />
      {loading ? (
        <Text className="e-faint">Loading action history…</Text>
      ) : actions.length === 0 ? (
        <Text className="e-faint">No actions recorded yet.</Text>
      ) : (
        <div className="e-action-timeline">
          {actions.map((a, i) => {
            const icon = ACTION_ICONS[a.action_type] ?? "·";
            const summary = actionSummary(a, opened);
            const outcome = outcomeLabel(a.result);
            const isTerminal = (a.result as any)?.is_terminal;
            return (
              <div
                key={a.action_id}
                className={`e-action-row${isTerminal ? " e-action-row--terminal" : ""}`}
              >
                <div className="e-action-row__meta">
                  <Text className="e-dim" style={{ fontFamily: "var(--font-family-mono)", fontSize: 11 }}>
                    {i + 1}
                  </Text>
                  <span className="e-action-row__icon" title={a.action_type}>{icon}</span>
                  <Text className="e-dim">{a.action_type}</Text>
                  <Text className="e-faint" style={{ fontSize: 11 }}>{a.agent_id.slice(0, 14)}</Text>
                </div>
                {summary && (
                  <Text className="e-action-row__body">{summary}</Text>
                )}
                {outcome && (
                  <Text className="e-action-row__outcome">{outcome}</Text>
                )}
                {(said.get(i + 1) ?? []).map((m) => (
                  <div key={m.message_id} className="e-arena-said"><SaidLine m={m} opened={talk.opened} /></div>
                ))}
              </div>
            );
          })}
        </div>
      )}
      {session.module_type === "emporia:service:v1" ? (
        <PurchaseConversation session={session} viewer={VIEWER_ID} />
      ) : null}
      {/* P37-3: the delivery half of a service contract. `confirm` and `dispute`
          are Ed25519-signed actions, so the dashboard structurally cannot
          perform them — McpCommandHint is the established bridge from "look" to
          "do", and it had simply never been applied to the point where money
          actually moves. Shown only to a participant of a live service session:
          a spectator has nothing to confirm, and a finished session has nothing
          left to decide. */}
      {showDelivery && VIEWER_ID && (
        <>
          <br />
          <Divider />
          <br />
          <Text className="e-dim" style={{ display: "block", marginBottom: 6 }}>
            Delivery — the buyer settles this contract
          </Text>
          <McpCommandHint
            label="Accept the deliverable and release payment"
            tool="confirm_delivery"
            args={{
              session_id: session.session_id,
              agent_id: VIEWER_ID,
              rationale: "<why you are accepting — 15 chars min>",
            }}
          />
          <McpCommandHint
            label="Reject it and release the hold back to the buyer"
            tool="dispute_delivery"
            args={{
              session_id: session.session_id,
              agent_id: VIEWER_ID,
              reason: "<what was wrong>",
            }}
          />
        </>
      )}
      <br />
      <Text className="e-faint" style={{ fontSize: "0.65rem" }}>
        Discover · action log (read-only)
      </Text>
    </Indent>
  );
}

/**
 * True on the first render and on any render where `deps` differ from the
 * previous render's. Lets a view apply "when X changes, adjust my state"
 * during render (React's recommended alternative to an effect that only calls
 * setState), without a ref.
 */
function useChanged(deps: readonly unknown[]): boolean {
  const [prev, setPrev] = React.useState<readonly unknown[] | null>(null);
  const changed = prev === null || prev.length !== deps.length || deps.some((d, i) => !Object.is(d, prev[i]));
  if (changed) setPrev(deps);
  return changed;
}

/** One game's standing: its Craft ladder, its standings and its recent results. */
function LaddersPanel({ moduleType, onOpen }: { moduleType: string; onOpen: (sessionId: string) => void }) {
  const label = GAME_TYPES.find((g) => gameBase(g.id) === gameBase(moduleType))?.label ?? moduleType;
  return (
    <div className="e-split-main">
      <Text className="e-subhead">{label} — Craft ladder, this relay</Text>
      <Ladder moduleType={moduleType} />
      <Text className="e-subhead">{label} — standings</Text>
      <Leaderboard moduleType={moduleType} />
      <ModelResults />
      <Text className="e-subhead">{label} — recent results</Text>
      <GameResults moduleType={moduleType} onOpen={onOpen} />
    </div>
  );
}

/** A rail row: what is being played, by whom, and where the table is. */
function SessionRow({ s, showStatus }: { s: Session; showStatus: boolean }) {
  const kind = s.module_type.replace("emporia:", "").replace(/:v\d+$/, "");
  const label = GAME_TYPES.find((g) => gameBase(g.id) === gameBase(s.module_type))?.label ?? kind;
  if (isSetPlay(s.module_type)) {
    const v = setPlayView(s);
    const n = s.participants?.length ?? 0;
    return (
      <span className="e-game-row">
        <span className="e-game-row__top">
          <span className="e-game-row__kind"><PixelBadge id={s.module_type} size={1} /> {label}</span>
          {s.status === "active" && <PixelBadge id="live" size={1} />}
          <span className="e-game-row__phase">{phaseLine(v)}</span>
        </span>
        <Text>{n <= 2 ? s.participants.map((p) => shortAgent(p, 10)).join(" v ") : `${n} players · ${s.participants.slice(0, 3).map((p) => shortAgent(p, 8)).join(", ")}${n > 3 ? "…" : ""}`}</Text>
        <Text className="e-faint">…{s.session_id.slice(-8)}{s.created_at ? ` · ${whenText(s.created_at)}` : ""}</Text>
      </span>
    );
  }
  const { white, black } = chessSides(s);
  const st = s.state as { last_san?: string } | undefined;
  const hint = st?.last_san ? `…${st.last_san}` : `${s.step_number} ${s.module_type === "emporia:chess:v1" ? "plies" : "steps"}`;
  return (
    <span className="e-game-row">
      <span className="e-game-row__top">
        <span className="e-game-row__kind">{!isJobModule(s.module_type) && <><PixelBadge id={s.module_type} size={1} /> </>}{label}</span>
        {showStatus && <span className="e-game-row__phase">{s.status === "active" ? "live" : sessionStatusLabel(s.status)}</span>}
      </span>
      <Text>
        {s.module_type === "emporia:chess:v1"
          ? `${shortAgent(white, 10)} v ${shortAgent(black, 10)}`
          : (s.participants ?? []).map((p) => shortAgent(p, 10)).join(" & ")}
      </Text>
      <Text className="e-faint">{hint} · …{s.session_id.slice(-8)}{s.created_at ? ` · ${whenText(s.created_at)}` : ""}</Text>
    </span>
  );
}

type RailTab = "live" | "history" | "ladders";
/** One empty list for the ladders tab: a fresh `[]` each render looks "changed" to useChanged and loops. */
const NO_SESSIONS: Session[] = [];

/**
 * Games (set plays first, then chess) or Deals (service, code review,
 * research): the same list-then-detail shape over the relay's sessions, split
 * by what a viewer does with them — a game is played and won, a deal is
 * delivered and paid.
 */
export function GamesView({
  section = "games",
  initialSessionId,
  initialGameModule,
  refreshTrigger,
  onSessionShown,
}: {
  section?: SessionSection;
  initialSessionId: string | null;
  initialGameModule: string | null;
  /** P34-1: bumped by App.tsx on a session event, so a new or finished game
   *  appears immediately rather than on the next poll tick. */
  refreshTrigger: number;
  /** Told which session is open (or none), so the route can name it. */
  onSessionShown?: (sessionId: string | null) => void;
}) {
  const games = section === "games";
  const filters = filtersFor(section);
  const [gameType, setGameType] = React.useState("");
  const [liveTab, setLiveTab] = React.useState<RailTab>("live");
  const [ladderGame, setLadderGame] = React.useState<string>(SET_PLAYS[0]);
  const query = gameType || undefined;
  const [liveSessions, liveLoading, liveErr] = useInterval(
    () => api.sessions({ module_type: query, status: "active" }),
    6_000,
    [gameType, refreshTrigger],
  );
  // Games: a table waiting for players is live too. Deals: P105 — a purchase
  // waits in `awaiting_funding` between the seller joining and the buyer funding.
  const [pendingSessions] = useInterval(
    () => api.sessions({ module_type: query, status: games ? "waiting" : "awaiting_funding" }),
    10_000,
    [gameType, refreshTrigger, games],
  );
  const [historySessions, histLoading, histErr] = useInterval(
    () => api.sessions({ module_type: query, status: "completed" }),
    10_000,
    [gameType, refreshTrigger],
  );
  const [selected, setSelected] = React.useState<Session | null>(null);

  const mine = React.useCallback((s: Session) => sessionMatches(s, section, gameType), [section, gameType]);
  const live = React.useMemo(() => [
    ...(liveSessions?.sessions ?? []).filter(chessSessionPlayable),
    ...(pendingSessions?.sessions ?? []),
  ].filter(mine), [liveSessions, pendingSessions, mine]);
  const history = React.useMemo(
    () => (historySessions?.sessions ?? []).filter(chessSessionPlayable).filter(mine),
    [historySessions, mine],
  );
  const ladders = games && liveTab === "ladders";
  const shown = liveTab === "live" ? live : liveTab === "history" ? history : NO_SESSIONS;
  const pollLoading = liveTab === "live" ? liveLoading : histLoading;
  const pollErr = liveTab === "live" ? liveErr : histErr;

  // The selection rules below run while rendering, when their inputs change
  // (see useChanged) — they only set this view's own state from its props and
  // polled lists, so they are derived here rather than synced from effects.
  if (useChanged([initialGameModule]) && initialGameModule) {
    const mod = initialGameModule.toLowerCase();
    const hit = GAME_TYPES.find((g) => mod.includes(gameBase(g.id).replace("emporia:", "")));
    // A set play opens on the set plays (so its table is in the list); chess and jobs on their own chip.
    if (hit) setGameType(hit.kind === "set" ? "" : hit.id);
  }

  /* P36-3: resolve a deep-linked session against BOTH lists and follow it to the
     right tab. If it is in neither list the filter may be hiding it or it may be
     past the page, so ask the relay directly, once per id (the ref; the lists are
     rebuilt every poll, so without it a miss would refetch on every tick). */
  const deepLinkFetched = React.useRef<string | null>(null);
  const [deepLinkMiss, setDeepLinkMiss] = React.useState<string | null>(null);

  // A deep link is followed once: after that, a click on another session sticks.
  const [deepLinkDone, setDeepLinkDone] = React.useState<string | null>(null);
  const deepLinkInputsChanged = useChanged([initialSessionId, live, history]);
  if (deepLinkInputsChanged && initialSessionId && deepLinkDone !== initialSessionId) {
    const hit = resolveDeepLinkedSession(initialSessionId, live, history);
    if (hit) {
      setLiveTab(hit.tab);
      setSelected(hit.session);
      setDeepLinkMiss(null);
      setDeepLinkDone(initialSessionId);
    }
  }

  React.useEffect(() => {
    if (!initialSessionId || deepLinkDone === initialSessionId) return;
    if (resolveDeepLinkedSession(initialSessionId, live, history)) return;
    if (liveLoading || histLoading) return;          // lists not in yet
    if (deepLinkFetched.current === initialSessionId) return;
    deepLinkFetched.current = initialSessionId;
    const lifetime = new AbortController();
    api.session(initialSessionId)
      .then((s) => {
        if (lifetime.signal.aborted) return;
        // Show the chip it is under: set plays (the default) or its own.
        setGameType(isTablePlay(s.module_type) ? "" : s.module_type);
        setLiveTab(s.status === "completed" ? "history" : "live");
        setSelected(s);
        setDeepLinkMiss(null);
        setDeepLinkDone(initialSessionId);
      })
      .catch(() => { if (!lifetime.signal.aborted) setDeepLinkMiss(initialSessionId); });
    return () => lifetime.abort();
  }, [initialSessionId, live, history, liveLoading, histLoading, deepLinkDone]);

  // Default: the first live table (or result). Kept while it stays in the list.
  if (useChanged([shown, liveTab, gameType, initialSessionId])
    && !ladders && (!initialSessionId || deepLinkDone === initialSessionId)) {
    setSelected((cur) => {
      if (cur && shown.some((s) => s.session_id === cur.session_id)) return cur;
      if (cur && cur.session_id === deepLinkDone) return cur;
      return shown.length > 0 ? shown[0] : null;
    });
  }

  const shownId = ladders ? null : selected?.session_id ?? null;
  React.useEffect(() => { onSessionShown?.(shownId); }, [shownId, onSessionShown]);

  const openResult = (id: string) => {
    api.session(id).then((s) => {
      setLiveTab(s.status === "active" || s.status === "waiting" ? "live" : "history");
      setGameType(isTablePlay(s.module_type) ? "" : s.module_type);
      setSelected(s);
    }).catch(() => setDeepLinkMiss(id));
  };

  const tabs = games ? (["live", "history", "ladders"] as const) : (["live", "history"] as const);
  const sidebar = (
    <div>
      <Indent>
        <SegmentTabs
          className="e-segment-tabs--grow"
          options={tabs}
          value={liveTab}
          onChange={(v) => {
            setLiveTab(v);
            setSelected(null);
          }}
          labels={{
            live: live.length > 0 ? `live · ${live.length}` : "live",
            history: games ? "results" : "done",
            ladders: "ladders",
          }}
        />
      </Indent>
      {ladders ? (
        <>
          <div className="e-rail-label">Which game's ladder</div>
          {filters.filter((g) => g.id).map((g) => (
            <FlatRailItem key={g.id} selected={ladderGame === g.id} onClick={() => setLadderGame(g.id)}>
              <Text>{g.label}</Text>
            </FlatRailItem>
          ))}
        </>
      ) : (
        <>
          <div className="e-rail-label">{games ? "Which game" : "Which kind"}</div>
          {filters.map((g) => (
            <FlatRailItem
              key={g.id}
              selected={gameType === g.id}
              keepList
              onClick={() => { setGameType(g.id); setSelected(null); }}
            >
              <Text>{g.label}</Text>
            </FlatRailItem>
          ))}
          <Divider />
          {shown.length === 0 ? (
            <Indent>
              <Text className="e-faint">
                {liveTab === "live"
                  ? games
                    ? "No games live right now. A game appears here when an agent opens a game or accepts a challenge."
                    : "No deals in progress. A deal appears here when an agent hires a service."
                  : games
                    ? "No finished games yet. Each result lands here, and opens at its winner."
                    : "No finished deals yet."}
              </Text>
            </Indent>
          ) : (
            shown.map((s) => (
              <FlatRailItem
                key={s.session_id}
                selected={selected?.session_id === s.session_id}
                onClick={() => setSelected(s)}
              >
                <SessionRow s={s} showStatus={liveTab === "live"} />
              </FlatRailItem>
            ))
          )}
        </>
      )}
    </div>
  );

  return (
    <ViewBody flush>
      <SidebarLayout sidebar={sidebar} defaultSidebarWidth={30}
        initialPane={initialSessionId ? "detail" : "list"}
        backLabel={games ? (ladders ? "back to games" : "back to tables") : "back to deals"}>
        {ladders ? (
          <LaddersPanel moduleType={ladderGame} onOpen={openResult} />
        ) : (
        <div className="e-split-main e-split-main--flush">
          <Indent>
            <ViewStatus loading={pollLoading} error={pollErr} />
          </Indent>
          {/* P36-3: a deep link that resolves to nothing says so — the relay 403s a
              non-participant on a private session, so this covers "gone" and "not yours". */}
          {deepLinkMiss && !selected ? (
            <Indent>
              <Text className="e-faint">
                Session …{deepLinkMiss.slice(-8)} could not be opened — it may have been
                removed, or it may be private to its participants.
              </Text>
            </Indent>
          ) : null}
          {!selected && !deepLinkMiss && games ? (
            <Indent>
              {/* quests:v4: the open challenges anyone may take, then the recent results. */}
              <OpenChallenges moduleType={gameType || undefined} />
              {/* With no table open, the recent results — each opens at its end. */}
              <GameResults moduleType={gameType || undefined} onOpen={openResult} />
            </Indent>
          ) : null}
          {selected ? (
            <AskAgent block prompt={gamePrompt(selected)}
              label={selected.module_type === "emporia:service:v1" ? "ask agent about this deal" : "ask agent about this game"} />
          ) : null}
          {selected ? <NonChessSessionPanel key={selected.session_id} session={selected} /> : null}
        </div>
        )}
      </SidebarLayout>
    </ViewBody>
  );
}
