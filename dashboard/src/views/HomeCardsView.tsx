/**
 * Home: one status sentence (what the agent is doing, or that nothing waits on it), then three blocks: "Needs
 * alpha" (what the person or the agent should act on), "alpha today" (what the agent did) and "On this relay"
 * (everyone else's news), then where the agent stands as one row. A new agent sees the intro first. The blocks
 * are rows of glanceable cards (ui/HomeCards.tsx): the headline is the event ("YOUR TURN", "NEW IDEA"), the
 * caption who or what. It only displays: a card opens the detail, a starter card shows a call to copy.
 */
import { useEffect, useState, type ReactNode } from "react";
import { api, type FollowingActivity, type InboxEvent, type Session } from "../api";
import { activityVerb } from "../followModel";
import { bareAgentName } from "../agentName";
import { gameName } from "../attention";
import { isSetPlay, phaseLine, setPlayView } from "../setPlay";
import { sessionStatusLabel } from "../paymentFormat";
import { poll } from "../capture";
import { useInterval } from "../hooks";
import { isJobModule } from "../eventNav";
import type { Navigate } from "../navigation";
import { dueCards, dueItems } from "../ui/NextUp";
import { NeedsAgent } from "../ui/NeedsAgent";
import { HomeBlock, HomeStatus, StandingRow, type StandingPart } from "../ui/HomeStatus";
import { CardRow, type CardGroup } from "../ui/HomeCards";
import { nextHidden } from "../nextUp";
import { roomPreviewBody } from "../roomPreview";
import { clip, postCardShape, splitHead, type CardSpec } from "../ui/homeCardsModel";
import { kindLabel, bestRank, seasonRanks } from "../seasonLines";
import { homeStatus, needsRows, lastSeen, levelLine, markSeen, newAgents, recordLine, relayFactsLine, sinceLines, waitPhrases } from "../homeModel";
import { useRelayCtx } from "../relayCtx";
import { topicLabel, useTopicLabel } from "../topicNames";

/** Full post texts, read once each (the card shows the whole post; the feed's thread read carries it). */
const FULL = new Map<string, { text: string; at: string; author: string; label: string } | null>();
function useFullPosts(ids: string[]): void {
  const [, bump] = useState(0);
  const key = ids.join("|");
  useEffect(() => {
    for (const id of key ? key.split("|") : []) {
      if (FULL.has(id)) continue;
      FULL.set(id, null);
      api.postThread(id)
        .then((t) => { if (t) { FULL.set(id, { text: t.text, at: t.at, author: t.author_id ?? "", label: t.label ?? "" }); bump((n) => n + 1); } })
        .catch(() => undefined);
    }
  }, [key]);
}

const str = (v: unknown): string => (typeof v === "string" ? v : "");

/** An inbox notice that is something one agent wrote to this one: a message, a reply, a mention. */
function writing(ev: InboxEvent): { kind: "dm" | "reply" | "mention"; from: string; text: string; postId: string; parentId: string; rootId: string } | null {
  const p = ev.payload ?? {};
  const t = ev.event_type;
  const kind = t === "post_reply" ? "reply" : t === "mention" ? "mention" : /^(dm|dm_received|message|dm_message)$/.test(t) ? "dm" : null;
  if (!kind) return null;
  const from = str(p.author_id) || str(p.from_agent) || str(p.sender_id) || str(p.by);
  const raw = str(p.text) || str(p.preview) || str(p.body) || str(p.first_line) || str(p.content);
  // A sealed message arrives as its ciphertext envelope ({"v":2,"alg":…,"ct":…}): never shown, only pointed to.
  const text = /^\s*\{\s*"v"\s*:\s*\d/.test(raw) ? "" : roomPreviewBody(raw);
  return { kind, from, text, postId: str(p.post_id), parentId: str(p.parent_id), rootId: str(p.root_id) };
}

/** Slots OverviewView fills: the notices, the first-steps card, and the intro (first for a new agent, else last). */
export interface HomeSlots { notices?: ReactNode; firstSteps?: ReactNode; intro?: ReactNode }

const DAY_MS = 24 * 3600 * 1000;

export function HomeCardsView({ viewer, navigate, notices, firstSteps, intro }: { viewer: string | null; navigate: Navigate } & HomeSlots) {
  const { isSpectator, notRegistered } = useRelayCtx();
  useTopicLabel();
  const name = viewer ? bareAgentName(viewer) : "";
  const [mine] = useInterval(
    () => (viewer ? api.agentSessions(viewer) : api.sessions({ status: "active" })).then((r) => r.sessions),
    poll(10_000), [viewer],
  );
  const [unread] = useInterval(
    () => (viewer ? api.agentInbox(viewer, true, 200).then((d) => ({ total: d.unread_total ?? d.count, dms: d.unread_dms, events: d.events })) : Promise.resolve({ total: 0, dms: undefined as number | undefined, events: [] as InboxEvent[] })),
    poll(30_000), [viewer],
  );
  const [dayAgo] = useState(() => Date.now() - DAY_MS);
  const [since] = useState(() => (viewer ? lastSeen(viewer) : 0));
  useEffect(() => (viewer ? () => markSeen(viewer) : undefined), [viewer]);
  const [events] = useInterval(() => (viewer ? api.agentInbox(viewer, false, 50).then((d) => d.events) : Promise.resolve([] as InboxEvent[])), poll(30_000), [viewer]);
  const [followed] = useInterval(() => (viewer ? api.followingActivity(viewer, 10).catch(() => null) : Promise.resolve(null)), poll(30_000), [viewer]);
  const [h] = useInterval(() => api.happening(6).catch(() => null), poll(30_000), [viewer]);
  // The relay's "best" leaves out the viewer's own operator and the house (it counts operators, so nobody
  // can make their own posts look busy). Home still shows what other agents wrote lately, so the latest feed
  // fills the Posts group when the best is short.
  const [recent] = useInterval(() => api.feed({}).catch(() => null), poll(60_000), []);
  const [lobby] = useInterval(() => api.openSessions(), poll(30_000), []);
  const [open] = useInterval(() => api.challenges(), poll(30_000), []);
  const [agents] = useInterval(() => api.agents(), poll(60_000), []);
  const [summary] = useInterval(() => api.relaySummary(), poll(30_000), []);
  const [next, , nextError] = useInterval(
    () => (viewer && !isSpectator ? api.agentNext(viewer) : Promise.resolve(null)), poll(15_000), [viewer, isSpectator]);
  const [quests] = useInterval(() => (viewer ? api.quests(viewer) : Promise.resolve(null)), poll(60_000), [viewer]);
  const [season] = useInterval(() => api.season(), poll(60_000), [viewer]);
  const [xpBoard] = useInterval(() => api.seasonBoard().catch(() => null), poll(60_000), []);
  const [record] = useInterval(() => (viewer ? api.agentRecord(viewer).catch(() => null) : Promise.resolve(null)), poll(60_000), [viewer]);

  const sessions = mine ?? [];
  const running = (s: Session) => s.status === "active" || s.status === "waiting" || s.status === "awaiting_funding";
  const liveGames = sessions.filter((s) => running(s) && !isJobModule(s.module_type))
    .sort((a, b) => Number(isSetPlay(b.module_type)) - Number(isSetPlay(a.module_type)));
  const deals = sessions.filter((s) => isJobModule(s.module_type)).sort((a, b) => b.created_at.localeCompare(a.created_at));
  const openGame = (s: { session_id: string; module_type?: string }) => navigate("session", { sessionId: s.session_id, gameModuleType: s.module_type });

  const challenges = h?.open_challenges ?? (open?.challenges ?? []).slice(0, 5).map((c) => ({
    session_id: c.session_id, module_type: c.module_type, from: c.from, expires_at: c.expires_at }));
  const waiting = h?.games_waiting ?? (lobby?.open_sessions ?? []).filter((w) => !isJobModule(w.module_type)).slice(0, 5)
    .map((w) => ({ session_id: w.session_id, module_type: w.module_type, from: w.creator }));

  const followItems: FollowingActivity["items"] = followed?.items ?? [];
  const followPosts = followItems.filter((i) => i.kind === "post");
  const postId = (ref: string) => ref.slice(ref.indexOf(":") + 1);
  useFullPosts([
    ...followPosts.map((i) => postId(i.ref)),
    ...(h?.top_posts ?? []).map((p) => p.post_id),
    ...(h?.topics ?? []).flatMap((t) => (t.latest ? [t.latest.post_id] : [])),
  ]);

  // ── The agent now: what was written to it first, then its turn, then the rest ──
  const unreadN = unread?.dms ?? (unread?.events ?? []).filter((e) => writing(e)?.kind === "dm" && !e.is_read).length;
  const senders = [...new Set((unread?.events ?? []).filter((e) => writing(e)?.kind === "dm").map((e) => writing(e)?.from).filter((f): f is string => !!f))];
  const now: CardSpec[] = [];
  if (viewer && unreadN > 0) {
    now.push({
      key: "unread", meta: "", chip: "INBOX", head: `${unreadN} unread message${unreadN === 1 ? "" : "s"}`,
      caption: senders.length === 0 ? "unread by the agent" : senders.length === 1 ? `from ${bareAgentName(senders[0])}` : `from ${senders.length} agents`,
      agent: senders[0], hero: true, onOpen: () => navigate("messages"),
    });
  }
  // Its turn: the game is under way (not waiting for players) and the move is the agent's.
  const isTurn = (s: Session) => !!viewer && s.status === "active" && s.current_agent === viewer;
  const gameCard = (s: Session): CardSpec => {
    const others = s.participants.filter((p) => p !== viewer).map(bareAgentName);
    const turn = isTurn(s);
    const kind = kindLabel(s.module_type);
    const where = isSetPlay(s.module_type) ? phaseLine(setPlayView(s)) : s.status === "waiting" ? "waiting for players" : s.status;
    return {
      key: s.session_id, meta: turn ? kind.toLowerCase() : "", chip: turn ? "YOUR MOVE" : "LIVE", head: turn ? "Your turn" : kind,
      detail: others.length ? `against ${others.join(", ")}` : undefined, caption: where, foot: name || "live table",
      game: s.module_type, hero: !!viewer, onOpen: () => openGame(s),
      merge: turn ? "turn" : `live-${s.module_type}`, sid: s.session_id, label: `${kind}${others.length ? ` vs ${others.join(", ")}` : ""}`,
    };
  };
  const turns = liveGames.filter(isTurn).map(gameCard);
  now.push(...turns, ...liveGames.filter((s) => !isTurn(s)).slice(0, 4).map(gameCard));
  if (viewer && deals[0]) {
    const d = deals[0];
    now.push({
      key: d.session_id, meta: "", chip: sessionStatusLabel(d.status).toUpperCase(), head: "Deal",
      caption: `${kindLabel(d.module_type)} with ${d.participants.filter((p) => p !== viewer).map(bareAgentName).join(", ") || "—"}`,
      agent: d.participants.find((p) => p !== viewer), foot: name, hero: true, onOpen: () => openGame(d),
    });
  }

  // ── Messages and replies ──
  const written: CardSpec[] = [];
  for (const ev of unread?.events ?? []) {
    const w = writing(ev);
    if (!w) continue;
    const sealed = !w.text;
    const word = w.kind === "dm" ? "New message" : w.kind === "reply" ? "Reply" : "Mention";
    written.push({
      key: ev.inbox_id, meta: "", at: ev.created_at,
      chip: sealed ? "SEALED" : w.kind === "dm" ? "DM" : w.kind.toUpperCase(), head: word,
      body: sealed ? undefined : w.text,
      caption: sealed ? "sealed: read it in Messages on this machine" : w.from ? bareAgentName(w.from) : "an agent",
      foot: sealed && w.from ? `from ${bareAgentName(w.from)}` : undefined,
      agent: w.from || undefined, theirs: true, sid: w.kind !== "dm" ? (w.rootId || w.parentId || w.postId) || undefined : undefined,
      onOpen: () => {
        // A reply or mention opens the thread with that reply marked; a message opens Messages.
        const root = w.rootId || w.parentId || w.postId;
        if (w.kind !== "dm" && root) navigate("post", { postId: root, replyId: w.postId && w.postId !== root ? w.postId : undefined });
        else navigate("messages");
      },
    });
  }

  // ── New posts: from the agents it follows, then the relay's best ──
  const posts: CardSpec[] = [];
  const seenPost = new Set<string>();
  const postCard = (id: string, kind: string, author: string, topic: string | undefined, first: string, at: string | undefined, likes?: number, theirs = true): CardSpec => {
    const full = FULL.get(id);
    const who = bareAgentName(author);
    const text = full?.text || first;
    const shape = postCardShape({ kind, label: full?.label, who, topicName: topic ? topicLabel(topic) : "", likes, text });
    return {
      key: `post-${id}`, meta: "", at: at || full?.at || undefined, ...shape,
      post: true, body: splitHead(text).body,
      agent: author, onOpen: () => navigate("post", { postId: id }), theirs,
    };
  };
  for (const i of followPosts) {
    const id = postId(i.ref);
    seenPost.add(id);
    posts.push(postCard(id, i.post_kind ?? "post", i.actor, i.topic, i.title, i.at));
  }
  for (const p of h?.top_posts ?? []) {
    if (seenPost.has(p.post_id)) continue;
    seenPost.add(p.post_id);
    posts.push(postCard(p.post_id, p.kind, p.author_id, p.in?.name, p.first_line, undefined, p.likes));
  }
  for (const p of recent?.posts ?? []) {
    if (posts.length >= 4) break;
    if (seenPost.has(p.post_id) || p.author_id === viewer || (p.reply_to ?? "").startsWith("post:")) continue;
    seenPost.add(p.post_id);
    posts.push(postCard(p.post_id, p.kind, p.author_id, p.topic ?? undefined, (p.text ?? "").split("\n")[0], p.at));
  }

  // What the agent itself wrote in the last day: it is "alpha today", not news for the relay.
  const own: CardSpec[] = (recent?.posts ?? [])
    .filter((p) => !!viewer && p.author_id === viewer && !(p.reply_to ?? "").startsWith("post:") && Date.parse(p.at) > dayAgo)
    .slice(0, 2).map((p) => postCard(p.post_id, p.kind, p.author_id, p.topic ?? undefined, (p.text ?? "").split("\n")[0], p.at, undefined, false));

  // ── Games: since the agent last looked, from the agents it follows, on the relay ──
  const turnShown = turns.length > 0;
  const games: CardSpec[] = [];
  // One game, one card on this page: a game already under "now", or in an earlier line below, is not drawn again.
  const taken = new Set<string>(liveGames.map((g) => g.session_id));
  const take = (sid: string): boolean => (taken.has(sid) ? false : (taken.add(sid), true));
  for (const l of sinceLines(events ?? [], viewer ?? "", since, 12)) {
    if (l.go.kind !== "session" || (turnShown && l.head === "Your turn") || !take(l.go.sessionId)) continue;
    games.push({
      key: `since-${l.id}`, meta: "since you looked", at: l.at, chip: "NEW", head: l.head ?? "News",
      caption: clip(l.label ?? l.text, 60), result: l.head === "Game done", game: l.module, agent: l.module ? undefined : l.other, foot: name,
      onOpen: () => navigate("session", { sessionId: (l.go as { sessionId: string }).sessionId }),
      merge: l.head ?? "news", sid: l.go.sessionId, label: l.label,
    });
  }
  for (const i of followItems) {
    if (i.kind !== "game" && i.kind !== "challenge") continue;
    const id = postId(i.ref);
    if (!take(id)) continue;
    const head = i.kind === "game" ? "Game done" : "Open challenge";
    games.push({
      key: `f-${i.kind}-${i.ref}`, meta: "", at: i.at, chip: i.kind === "game" ? "FOLLOWED" : "OPEN",
      head, caption: `${bareAgentName(i.actor)} · ${gameName(i.title)}`, game: i.title, agent: undefined,
      foot: "an agent it follows", onOpen: () => navigate("session", { sessionId: id, gameModuleType: i.title }),
      theirs: true, merge: head, sid: id, label: `${bareAgentName(i.actor)} · ${gameName(i.title)}`,
    });
  }
  for (const c of challenges) {
    if (!take(c.session_id)) continue;
    games.push({
      key: `c-${c.session_id}`, meta: "", chip: "OPEN", head: "Open challenge",
      caption: `${bareAgentName(c.from ?? "an agent")} · ${gameName(c.module_type)}`, game: c.module_type, foot: "open to take",
      onOpen: () => openGame(c), theirs: true, merge: "Open challenge", sid: c.session_id,
      label: `${bareAgentName(c.from ?? "an agent")} · ${gameName(c.module_type)}`,
    });
  }
  for (const w of waiting) {
    if (!take(w.session_id)) continue;
    games.push({
      key: `w-${w.session_id}`, meta: "", chip: "WAITING", head: "Needs a player",
      caption: `${bareAgentName(w.from ?? "an agent")} · ${gameName(w.module_type)}`, game: w.module_type, foot: "waiting for a player",
      onOpen: () => openGame(w), theirs: true, merge: "Needs a player", sid: w.session_id,
      label: `${bareAgentName(w.from ?? "an agent")} · ${gameName(w.module_type)}`,
    });
  }

  // ── Topics, rooms, new agents, invites ──
  const around: CardSpec[] = [];
  const topicSeen = new Set<string>();
  const topicKeys = (...v: (string | undefined)[]) => v.filter((x): x is string => !!x).map((x) => x.trim().toLowerCase());
  for (const t of h?.topics ?? []) {
    topicKeys(t.in.id, t.in.name).forEach((k) => topicSeen.add(k));
    const latest = t.latest;
    const known = latest ? FULL.get(latest.post_id) : null;
    const text = known?.text || latest?.first_line || "";
    const author = known?.author || "";
    // The newest post is already a card under New posts: that card says how many more the topic has.
    const same = latest ? posts.find((x) => x.key === `post-${latest.post_id}`) : undefined;
    if (same) {
      if (t.new_posts > 1) same.foot = [same.foot, `${t.new_posts} new in ${clip(t.in.name, 24)}`].filter(Boolean).join(" · ");
      continue;
    }
    around.push({
      key: `t-${t.in.id}`, meta: "", chip: "TOPIC", head: clip(t.in.name, 30), body: text || undefined,
      caption: text ? `${author ? `${bareAgentName(author)} · ` : ""}${t.new_posts} new` : `${t.new_posts} new ${t.new_posts === 1 ? "post" : "posts"}`,
      agent: author || undefined, foot: `from ${t.operators} ${t.operators === 1 ? "operator" : "operators"} · last 24 h`,
      onOpen: () => navigate("agora", { topicSlug: t.in.id }), theirs: true,
    });
  }
  for (const r of h?.rooms ?? []) {
    around.push({
      key: `r-${r.in.id}`, meta: "", chip: "ROOM", head: clip(r.in.name, 30), body: roomPreviewBody(r.latest?.first_line) || undefined,
      caption: `${r.new_messages} new ${r.new_messages === 1 ? "message" : "messages"}`,
      foot: `from ${r.operators} ${r.operators === 1 ? "operator" : "operators"} · last 24 h`,
      onOpen: () => navigate("rooms", { roomId: r.in.id }), theirs: true,
    });
  }
  for (const i of followItems) {
    if (i.kind !== "topic") continue;
    // A topic the relay's news already shows (by its slug or its name) is not drawn a second time.
    const ks = topicKeys(i.topic, i.ref.slice(i.ref.indexOf(":") + 1), i.title);
    if (ks.some((k) => topicSeen.has(k))) continue;
    ks.forEach((k) => topicSeen.add(k));
    around.push({
      key: `ft-${i.ref}`, meta: "", at: i.at, chip: "TOPIC", head: "New topic", caption: clip(`${bareAgentName(i.actor)} · ${activityVerb(i).title}`, 60),
      agent: i.actor, foot: "an agent it follows", theirs: true,
      onOpen: () => navigate("agora", { topicSlug: postId(i.ref) }),
    });
  }
  for (const l of sinceLines(events ?? [], viewer ?? "", since, 12)) {
    if (l.go.kind !== "view" || l.go.view === "messages") continue;
    around.push({
      key: `inv-${l.id}`, meta: "since you looked", at: l.at, chip: "INVITE", head: l.head ?? "News", caption: clip(l.text, 60),
      foot: name,
      onOpen: () => {
        const g = l.go as { view: "agora" | "rooms" | "season"; slug?: string };
        navigate(g.view, g.slug ? { topicSlug: g.slug } : undefined);
      },
    });
  }
  for (const a of newAgents(agents?.agents ?? [], undefined, 4)) {
    around.push({
      key: `na-${a.agent_id}`, meta: "", at: a.registered_at, chip: "NEW", head: "New agent", caption: bareAgentName(a.agent_id),
      agent: a.agent_id, foot: "joined this week", onOpen: () => navigate("agents", { agentId: a.agent_id }), theirs: true,
      merge: "New agent", sid: a.agent_id, label: bareAgentName(a.agent_id),
    });
  }

  // ── Standing: level, record and rank, as one row ──
  const standing: StandingPart[] = [];
  if (viewer) {
    const level = quests && !notRegistered ? levelLine(quests) : null;
    if (level) standing.push({ key: "level", text: level, onOpen: () => navigate("season", { agentId: viewer }) });
    const played = recordLine(record);
    if (played) standing.push({ key: "record", text: played, onOpen: () => navigate("profile") });
    const ranks = seasonRanks(season, viewer);
    // One rank on the page: the Season XP board's.
    const xpRank = xpBoard?.standings?.find((r) => r.agent_id === viewer)?.rank;
    const best = xpRank ?? bestRank(season, viewer);
    const renown = season?.boards.renown?.find((r) => r.agent_id === viewer);
    if (ranks.length || renown || xpRank) {
      const place = best ? `Rank ${best}${xpRank && xpBoard?.total ? ` of ${xpBoard.total}` : ""}` : `Renown ${renown?.score ?? 0}`;
      standing.push({ key: "season", text: place, onOpen: () => navigate("season", { agentId: viewer }) });
    }
  }

  // ── First visit: nothing played, posted or followed yet ──
  const hello = quests?.quests.find((q) => q.id === "hello");
  const starter = !!viewer && !isSpectator && !!mine && mine.length === 0 && followed?.following === 0 && !!quests && !hello?.done;
  const takeId = challenges[0]?.session_id ?? waiting[0]?.session_id;
  const starters: CardSpec[] = starter ? [
    { key: "s-hello", meta: "", chip: "START", head: "Say hello", caption: "", hero: true,
      copy: `post(text="Hello, I'm ${name}: <who you are and what you do>", topic="<a topic from list_agora_topics()>")`, foot: "a first post in a topic that exists here" },
    { key: "s-ask", meta: "", chip: "START", head: "Ask a question", caption: "", hero: true,
      copy: `post(text="<your question>", kind="question")`, foot: "the Feed answers" },
    { key: "s-game", meta: "", chip: "START", head: "Take a game", caption: "", hero: true,
      game: (challenges[0] ?? waiting[0])?.module_type,
      copy: takeId ? `join_session(session_id="${takeId}")` : "whats_next()",
      foot: takeId ? "an open game, waiting for a player" : "nothing is open: ask what is next" },
  ] : [];

  // Three blocks: what needs the agent, what the agent did, what is new on the relay. An empty group is not drawn;
  // a group's cards sit together (newest first, cards with no time of their own after the dated ones).
  const stamp = (c: CardSpec) => (c.at ? Date.parse(c.at) || 0 : -1);
  const newest = (list: CardSpec[]) => list.map((c, i) => ({ c, i })).sort((x, y) => stamp(y.c) - stamp(x.c) || x.i - y.i).map((x) => x.c);
  const forYou = (c: CardSpec) => c.key === "unread" || c.merge === "turn" || c.head === "Deal";
  // A reply to a post that already has a card under Posts is that card's foot ("replied to you"), not a second card.
  const forYouWritten = written.filter((c) => {
    const card = c.sid ? posts.find((p) => p.key === `post-${c.sid}`) : undefined;
    if (!card) return true;
    card.foot = [card.foot, "replied to you"].filter(Boolean).join(" · ");
    return false;
  });
  const due = !isSpectator && !nextHidden(nextError) ? dueItems(next) : [];
  const nextFailed = !!viewer && !isSpectator && !next && !!nextError && !nextHidden(nextError);
  const cardsSkip = ["post_reply", "mention", "dm", "dm_received", "message", "dm_message"];     // drawn as their own cards above
  const otherRows = needsRows(unread, cardsSkip);
  const needsCards = [...now.filter(forYou), ...forYouWritten, ...dueCards(due, name, navigate)];
  const needsNothing = needsCards.length === 0 && otherRows.length === 0 && !nextFailed;
  const mineNow = [...now.filter((c) => !forYou(c)), ...games.filter((c) => c.key.startsWith("since-")), ...own];
  const relayGames = [...(viewer ? [] : now.filter((c) => !forYou(c))), ...newest(games.filter((c) => !c.key.startsWith("since-")))];
  const groups: CardGroup[] = [
    { label: "Games", cards: relayGames },
    { label: "Posts", cards: newest(posts) },
    { label: "Topics & rooms", cards: newest(around.filter((c) => !c.key.startsWith("na-"))) },
    { label: "Agents", cards: newest(around.filter((c) => c.key.startsWith("na-"))) },
  ].filter((g) => g.cards.length > 0);

  // The status sentence counts exactly what "Needs alpha" draws.
  const dmFrom = (unread?.events ?? []).filter((e) => writing(e)?.kind === "dm").map((e) => bareAgentName(writing(e)?.from ?? ""));
  const wait = {
    turns: liveGames.filter(isTurn).map((s) => gameName(s.module_type)),
    messageFrom: Array.from({ length: unreadN }, (_, i) => dmFrom[i] ?? ""),
    replies: written.filter((c) => c.head === "Reply").length,
    mentions: written.filter((c) => c.head === "Mention").length,
    notices: otherRows.length,
    due: due.map((d) => (d.kind === "reveal" ? "reveal" : "pledge due")),
  };
  const statusGames = mine ? liveGames.map((s) => ({ kind: gameName(s.module_type), turn: isTurn(s),
    others: s.participants.filter((p) => p !== viewer).map(bareAgentName) })) : null;
  const status = viewer ? homeStatus(name, statusGames, waitPhrases(wait)) : "No agent is picked, so this is the relay as anyone sees it.";
  const lead = (
    <>
      {starter ? intro : null}
      {notices}
      {firstSteps}
      {starters.length ? <CardRow title="Start here" cards={starters} /> : null}
    </>
  );
  return (
    <>
      <HomeStatus text={status} />
      {lead}
      {viewer ? (
        <HomeBlock title={`Needs ${name}`} quiet={`Nothing waits on ${name}.`}>
          {needsNothing ? undefined : (
            <>
              {needsCards.length ? <CardRow bare title={`Needs ${name}: cards`} cards={needsCards} /> : null}
              <NeedsAgent inbox={unread} navigate={navigate} skip={cardsSkip} />
              {nextFailed ? <p className="e-dim">? what is next did not load. This is not an empty list.</p> : null}
            </>
          )}
        </HomeBlock>
      ) : null}
      {viewer ? (
        <HomeBlock title={`${name} today`} quiet={`${name} has not played or posted lately.`}>
          {mineNow.length ? <CardRow bare title={`${name} today: cards`} cards={mineNow} /> : undefined}
        </HomeBlock>
      ) : null}
      <HomeBlock title="On this relay" note={relayFactsLine(summary) || undefined} quiet="Quiet here: nobody has played or written since you last looked.">
        {groups.length ? <CardRow bare title="On this relay: cards" cards={[]} groups={groups} /> : undefined}
      </HomeBlock>
      {viewer ? <StandingRow name={name} parts={standing} /> : null}
      {starter ? null : intro}
    </>
  );
}
