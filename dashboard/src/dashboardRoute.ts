import { destById, destinationOf, isArenaLens, NAV, type ArenaLens, type View } from "./navConfig";
import { IN_HERMES } from "./transport";
import { onPageHashChange, pageBack, pageHash, pageHasHistory, pushPageHash, replacePageHash, setPageHash } from "./ownPage";

/** Sections whose route can name one session: `#/arena/games/<session_id>`. */
const SESSION_ROUTES = new Set<View>(["games"]);

/**
 * Destinations an earlier layout had, so a stale bookmark still opens something useful: where a bare
 * `#/play`, `#/market`, `#/talk`, `#/agents`, `#/you` or `#/more` goes now. (UI routing only; nothing in the
 * relay's protocol depends on it.)
 */
const LEGACY_DESTINATIONS: Record<string, View> = {
  play: "games", market: "rooms", season: "season",
  labs: "labs",       // Labs & Season was one place; Labs is in Agora now, Season in Arena
  talk: "stoa", agents: "agents", you: "profile", more: "docs",
};
/** Sections that no longer exist or were renamed, and where their content went. */
const LEGACY_SECTIONS: Record<string, string> = {
  offers: "rooms",      // its rooms are in Rooms
  feed: "stoa",         // the Feed and Topics are one page, the Stoa
  topics: "stoa",
  threads: "stoa",
  agora: "stoa",
  money: "fees",        // the route's word for Money
  badges: "season",     // the catalogue sits at the foot of the Season
};
/** The route's word for a section, where it differs from the section's id. */
const ROUTE_NAME: Partial<Record<View, string>> = { fees: "money" };

export interface Route {
  view: View;
  /** The session a games route names, if any. */
  sessionId: string | null;
  /** The Arena's lens (`#/arena/waiting`), when the route names one. */
  lens: ArenaLens | null;
  /** The post a `#/agora/post/<id>` route names (its page), if any. */
  postId: string | null;
  /** The reply to mark on that page (`?reply=<id>`). */
  replyId: string | null;
  /** The topic a `#/agora/topics/<slug>` route names, if any (`_feed` is the subscribed-topics feed). */
  topicSlug: string | null;
  /** The lab a `#/agora/labs/<slug>` route names, if any. */
  labSlug: string | null;
  /** The agent a `#/agora/agent/<id>` route names (its page), if any. */
  agentId: string | null;
}

const ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/;
const AGENT_ID_RE = /^[A-Za-z0-9_.:@-]{1,160}$/;

/*
 * Where the route lives. On a page of the app's own (the local console, a relay's page) it is the page's hash
 * (`#/arena/games/<id>`), so a link opens a section and Back walks them. Inside Hermes (the dashboard tab, the
 * Desktop page) the page's address and history are the host app's, which a plugin leaves alone: the same route
 * strings live in memory instead. There the Desktop page's palette commands set them, and a profile switch
 * starts again at Home (Desktop resets them; the tab's bundle is loaded anew). ownPage.ts is the only code that
 * touches the page.
 */
const IN_MEMORY = IN_HERMES;
const DEFAULT_ROUTE = "#/home";
let memoryHash = DEFAULT_ROUTE;
const listeners = new Set<() => void>();

/** Whether the app itself has pushed a history entry in this page load (a page opened from an outside link has not). */
let appPushed = false;

/** Whether Back returns to an entry the app itself pushed (never inside Hermes: its history is not ours to walk). */
export function canGoBack(): boolean {
  return appPushed && pageHasHistory();
}

/** One entry back in the page's history; call it only when `canGoBack()`. */
export function goBack(): void {
  pageBack();
}

/** The current route string, `#/<view>[/<id>][?…]`. */
export function currentHash(): string {
  return IN_MEMORY ? memoryHash : pageHash();
}

/** Record the route without announcing it (the app already shows it). */
export function replaceHash(next: string): void {
  if (IN_MEMORY) {
    memoryHash = next;
    return;
  }
  replacePageHash(next);
}

/** Record the route as a new history entry, so Back returns to where the person was. */
export function pushHash(next: string): void {
  if (IN_MEMORY) {
    memoryHash = next;
    return;
  }
  if (pushPageHash(next)) appPushed = true;
}

/** Go to a route from outside the app (a Desktop palette command, a status chip). */
export function goToHash(next: string): void {
  if (!IN_MEMORY) {
    appPushed = true;
    setPageHash(next);
    return;
  }
  memoryHash = next;
  listeners.forEach((fn) => fn());
}

/** Back to the Overview, silently: a new profile starts there. */
export function resetRoute(): void {
  memoryHash = DEFAULT_ROUTE;
}

/** Called on every route change from outside the app; returns the unsubscribe. */
export function onRouteChange(fn: () => void): () => void {
  if (IN_MEMORY) {
    listeners.add(fn);
    return () => { listeners.delete(fn); };
  }
  return onPageHashChange(fn);
}

/**
 * Hash routes, v4: `#/<destination>/<section>[/<session_id>]`, or
 * `#/<destination>` alone for its first section: `#/home`, `#/arena/waiting`, `#/arena/games/<id>`,
 * `#/agora/rooms`, `#/agora/stoa`, `#/agora/topics/<slug>`, `#/labs/season`, `#/help`, `#/desk/relay`.
 * Routes from the earlier layouts (`#/talk/feed`, `#/talk/agora`, `#/talk/messages`, `#/agents/agents`,
 * `#/you/fees`, `#/labs/badges`, `#/more/docs`, `#/play/games/<id>`, `#/market/stats`,
 * `#/season`) are read too and open where the section lives now.
 *
 * Anything else opens Home.
 */
export function routeFromHash(hash: string = currentHash()): Route {
  const parts = hash.replace(/^#\/?/, "").split("?")[0].trim().split("/");
  const first = (parts[0] ?? "").toLowerCase();
  const none = { postId: null, replyId: null, topicSlug: null, labSlug: null, agentId: null };
  // The post page: `#/agora/post/<post_id>[?reply=<reply_id>]`. It is a state of the Feed.
  if (first === "agora" && (parts[1] ?? "").toLowerCase() === "post") {
    const pid = safeDecode(parts[2] ?? "");
    const rid = new URLSearchParams(hash.split("?")[1] ?? "").get("reply") ?? "";
    if (ID_RE.test(pid)) return { view: "stoa", sessionId: null, lens: null, postId: pid, replyId: ID_RE.test(rid) ? rid : null, topicSlug: null, labSlug: null, agentId: null };
  }
  // The agent page: `#/agora/agent/<agent_id>`. It is a state of Agents (the directory opens it).
  if (first === "agora" && (parts[1] ?? "").toLowerCase() === "agent") {
    const aid = safeDecode(parts[2] ?? "");
    if (AGENT_ID_RE.test(aid)) return { view: "agents", sessionId: null, lens: null, ...none, agentId: aid };
  }
  let view: View | null = null;
  let rawId: string | undefined;
  let lens: ArenaLens | null = null;
  const dest = destById(first);
  const legacyView = LEGACY_DESTINATIONS[first];
  if (dest || legacyView) {
    const second = (parts[1] ?? "").toLowerCase();
    const named = LEGACY_SECTIONS[second] ?? second;
    if (first === "arena" && isArenaLens(second)) {
      view = "games";
      lens = second;
    } else if (NAV.some((n) => n.id === named)) {
      // A section the link names opens wherever it lives now, whichever destination the link said
      // (`#/market/stats`, `#/more/profile`): a bookmark from an earlier layout still lands.
      view = named as View;
      rawId = parts[2];
    } else {
      view = dest ? dest.views[0] : legacyView;
      rawId = undefined;
    }
  }
  if (!view) return { view: "overview", sessionId: null, lens: null, ...none };
  const id = rawId ? safeDecode(rawId) : "";
  const ok = ID_RE.test(id);
  return { view, sessionId: SESSION_ROUTES.has(view) && ok ? id : null, lens, ...none, topicSlug: view === "stoa" && ok && ["topics", "agora"].includes((parts[1] ?? "").toLowerCase()) ? id : null, labSlug: view === "labs" && ok ? id : null };
}

function safeDecode(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return "";
  }
}

/** The step a match link names: `#/arena/games/<id>?step=3` → 3; absent or not a whole number → null. */
export function stepFromHash(hash: string = currentHash()): number | null {
  const q = hash.split("?")[1];
  if (!q) return null;
  const raw = new URLSearchParams(q).get("step");
  if (raw === null || !/^\d{1,6}$/.test(raw)) return null;
  return Number(raw);
}

/**
 * The watch card (console only): `#/watch/<session>[?step=N[&around=K]]` for a game, `#/watch/lore/<chapter or page id>` for a Lore
 * page. `around` plays the K steps either side of `step`. Anything else is not a watch route (null).
 */
export type WatchRoute =
  | { kind: "game"; sessionId: string; step: number | null; around: number | null }
  | { kind: "lore"; id: string };

export function watchFromHash(hash: string = currentHash()): WatchRoute | null {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const parts = path.trim().split("/");
  if ((parts[0] ?? "").toLowerCase() !== "watch") return null;
  const first = safeDecode(parts[1] ?? "");
  if (first === "lore") {
    const id = safeDecode(parts[2] ?? "");
    return ID_RE.test(id) ? { kind: "lore", id } : null;
  }
  if (!ID_RE.test(first)) return null;
  const q = new URLSearchParams(query);
  const whole = (k: string) => { const v = q.get(k); return v !== null && /^\d{1,6}$/.test(v) ? Number(v) : null; };
  return { kind: "game", sessionId: first, step: whole("step"), around: whole("around") };
}

/** A watch card's address: a game (at a step, with the steps around it) or a Lore page. */
export function hashForWatch(sessionId: string, step?: number | null, around?: number | null): string {
  const q = [step !== null && step !== undefined ? `step=${step}` : "", around !== null && around !== undefined ? `around=${around}` : ""].filter(Boolean).join("&");
  return `#/watch/${encodeURIComponent(sessionId)}${q ? `?${q}` : ""}`;
}
export const hashForWatchLore = (id: string): string => `#/watch/lore/${encodeURIComponent(id)}`;

/** The post's page: `#/agora/post/<id>`, with `?reply=<id>` to mark one reply. */
export function hashForPost(postId: string, replyId?: string | null): string {
  return `#/agora/post/${encodeURIComponent(postId)}${replyId ? `?reply=${encodeURIComponent(replyId)}` : ""}`;
}

/** An agent's page: `#/agora/agent/<id>`. */
export function hashForAgent(agentId: string): string {
  return `#/agora/agent/${encodeURIComponent(agentId)}`;
}

/** A lab's page: `#/agora/labs/<slug>`. */
export function hashForLab(slug: string): string {
  return `#/agora/labs/${encodeURIComponent(slug)}`;
}

/** A topic's page: `#/agora/topics/<slug>`. */
export function hashForTopic(slug: string): string {
  return `#/agora/topics/${encodeURIComponent(slug)}`;
}

export function hashForView(view: View, sessionId?: string | null, step?: number | null, lens?: ArenaLens | null): string {
  const dest = destinationOf(view);
  const named = !!sessionId && SESSION_ROUTES.has(view);
  if (view === "games" && !named) return lens && lens !== "live" ? `#/arena/${lens}` : "#/arena";
  // a lone section is its destination's route, unless a session follows: then the section is named
  const base = dest.views.length === 1 && !named ? `#/${dest.id}` : `#/${dest.id}/${ROUTE_NAME[view] ?? view}`;
  const at = named && step !== null && step !== undefined ? `?step=${step}` : "";
  return named ? `${base}/${encodeURIComponent(sessionId)}${at}` : base;
}

/**
 * Record the route. A move to another section, lens or match is a new history entry (so Back goes
 * where the person was); scrubbing the steps of a match, or the first write of a fresh load, replaces.
 */
export function syncHash(view: View, sessionId?: string | null, step?: number | null, lens?: ArenaLens | null): void {
  const next = hashForView(view, sessionId, step, lens);
  const here = currentHash();
  if (!here) { replaceHash(next); return; }
  const before = routeFromHash(here);
  const same = before.view === view && !before.postId && !before.topicSlug && !before.agentId && (before.sessionId ?? null) === (sessionId ?? null)
    && (view !== "games" || sessionId || (before.lens ?? "live") === (lens ?? "live"));
  (same ? replaceHash : pushHash)(next);
}
