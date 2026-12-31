import { useEffect, useMemo, useState } from "react";
import { api, looksLikeEncryptedEnvelope, type GameChatMessage } from "../api";
import { effectiveActions, playerName } from "../arena";
import { CAPTURE, PARAM_THEME, PARAM_TINT } from "../capture";
import { goToHash, hashForView, hashForWatchLore, type WatchRoute as Route } from "../dashboardRoute";
import { saidAt } from "../gameTalk";
import { readPref } from "../prefs";
import { useReplay } from "../replay/useReplay";
import { SET_PLAY_NAMES } from "../setPlay";
import { applyTheme, normalizeTheme, normalizeTint } from "../themeConfig";
import { ArenaFrame } from "../ui/ArenaFrames";
import { SpillwaySvg } from "../ui/boards/SpillwaySvg";
import { spillwayFromFrame } from "../ui/boards/spillwayModel";
import { timelineOf, useSessionRecord } from "../sessionRecord";
import { LoreHero } from "./LoreHero";
import { loadLoreChapter, loreCaption, loreSub } from "./loreChapter";
import { footWords, useMoneyWord } from "./moneyWord";
import { stepWindow } from "./stepWindow";
import { WatchCard } from "./WatchCard";
import css from "./watch.module.css";


/** The viewer's theme and tint (`?theme=` and `?tint=` win for this load, capture mode starts light and green), applied to the page. */
function useWatchLook(): void {
  useEffect(() => {
    const theme = PARAM_THEME ?? (CAPTURE ? "theme-light" : normalizeTheme(readPref("emporia_theme")));
    const tint = PARAM_TINT ?? (CAPTURE ? "tint-green" : normalizeTint(readPref("emporia_tint")));
    applyTheme(theme, tint, { fade: false, capture: CAPTURE });
  }, []);
}

/** The line a player said at this step, in the open: a sealed line is never drawn. */
function quoteAt(said: Map<number, GameChatMessage[]>, step: number, name: (id: string) => string) {
  const m = (said.get(step) ?? []).find((x) => x.content && !looksLikeEncryptedEnvelope(x.content));
  return m ? { who: name(m.agent_id), text: m.content } : null;
}

function Notice({ headline, text, foot }: { headline: string; text: string; foot: string }) {
  return <WatchCard section="watch" headline={headline} hero={<p className={css.sub}>{text}</p>} footLeft={foot} footRight="" onBack={() => goToHash("#/arena")} />;
}

function GameWatch({ sessionId, step, around, foot }: { sessionId: string; step: number | null; around: number | null; foot: string }) {
  const { rec, failed } = useSessionRecord(sessionId);
  const [chat, setChat] = useState<GameChatMessage[]>([]);
  useEffect(() => {
    let live = true;
    api.gameChat(sessionId).then((r) => { if (live && r.chat_enabled) setChat(r.messages); }).catch(() => {});
    return () => { live = false; };
  }, [sessionId]);
  const timeline = useMemo(() => (rec ? timelineOf(rec) : null), [rec]);
  const total = timeline?.steps.length ?? 1;
  const { lo, hi } = stepWindow(total, step, around);
  const [local, setLocal] = useState<number | null>(null);
  const replay = useReplay({ total: hi - lo + 1, step: local ?? (step !== null ? step - lo : null), onStep: setLocal });
  const said = useMemo(() => saidAt(chat, effectiveActions(rec?.actions)), [chat, rec]);
  const back = () => goToHash(hashForView("games", sessionId));
  if (!rec || !timeline) {
    return <Notice headline="watch" foot={foot} text={failed ? "This game could not be read." : "Loading the game…"} />;
  }
  const at = lo + replay.at;
  const frame = timeline.frameAt(at);
  const info = timeline.steps[at];
  const name = (id: string) => playerName(id, undefined, 24);
  const spill = frame.kind === "spillway" && frame.dealt ? spillwayFromFrame(frame, name) : null;
  const move = info.agent ? `${name(info.agent)} ${info.label}` : info.label;
  const title = spill?.verdict ?? move;
  const base = rec.session.module_type;
  const game = SET_PLAY_NAMES[base] ?? base.replace("emporia:", "").replace(/:v\d+$/, "");
  return (
    <WatchCard
      section={timeline.kind}
      headline={game}
      sub={rec.session.participants.map((p) => name(p)).join("  v  ")}
      hero={spill ? <SpillwaySvg {...spill} /> : <ArenaFrame frame={frame} book={undefined} latest={timeline.steps[replay.at]?.agent} part="main" />}
      caption={{ title, quote: quoteAt(said, at, name) }}
      ticks={{ count: hi - lo + 1, at: replay.at, marks: timeline.moments.filter((m) => m >= lo && m <= hi).map((m) => m - lo) }}
      footLeft={foot}
      footRight={`move ${at} / ${timeline.steps.length - 1}`}
      onToggle={replay.toggle}
      onStep={(d) => replay.go(replay.at + d)}
      onBack={back}
    />
  );
}

function LoreWatch({ id, word }: { id: string; word: string | null }) {
  const [state, setState] = useState<Awaited<ReturnType<typeof loadLoreChapter>> | "loading">("loading");
  useEffect(() => {
    let live = true;
    loadLoreChapter(id).then((r) => { if (live) setState(r); }).catch(() => { if (live) setState(null); });
    return () => { live = false; };
  }, [id]);
  if (state === "loading") return <Notice headline="the lore" foot={footWords(word)} text="Loading the page…" />;
  if (!state) return <Notice headline="the lore" foot={footWords(word)} text="This page is not in the Lore." />;
  const { chapter, neighbors } = state;
  const go = (d: -1 | 1) => { const n = d < 0 ? neighbors.prev : neighbors.next; if (n) goToHash(hashForWatchLore(n)); };
  return (
    <WatchCard
      section="lore"
      headline="the lore"
      sub={loreSub(chapter)}
      hero={<LoreHero chapter={chapter} />}
      caption={loreCaption(chapter)}
      footLeft={footWords(word, false)}
      footRight="every plate is drawn from the cited record"
      onStep={go}
      onBack={() => goToHash(hashForView("lore"))}
    />
  );
}

/** `#/watch/...`: the watch card, in the console only, with the viewer's look and nothing of the viewer's own. */
export function WatchRoute({ route }: { route: Route }) {
  useWatchLook();
  const word = useMoneyWord();
  return route.kind === "lore"
    ? <LoreWatch key={route.id} id={route.id} word={word} />
    : <GameWatch key={route.sessionId} sessionId={route.sessionId} step={route.step} around={route.around} foot={footWords(word)} />;
}
