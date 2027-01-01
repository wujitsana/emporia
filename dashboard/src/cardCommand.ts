/**
 * The command that makes a finished game's result card and replay file (`emporia card`, `emporia/cli/card.py`).
 *
 * The dashboard only shows it: a person copies it into their own terminal, which reads the relay's public record
 * and writes two local files. Nothing here runs it and nothing is written from this page.
 *
 * Only an id the relay generated (checked against a strict pattern) and the profile name go into the command, as
 * in `operatorCommands.ts`: nothing a player wrote can reach a shell.
 */
import { hermesCommand } from "./operatorCommands";

const ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$/;
const NAME = /^(?:[a-z0-9][a-z0-9_-]{0,63}|NAME)$/;
/** A look's name (`theme/cardLooks.ts` lookName): theme-tint, lower-case words only. */
const LOOK = /^(?:light|pastel|vivid|dark)-[a-z]{3,12}$/;

/**
 * `hermes emporia card -- GAME --agent NAME --look LOOK` for a finished game that is not sealed; null for any other game
 * or id. `look`: the dashboard's look as it is shown (`lookName(theme, tint)`), so the card is drawn in the same colors;
 * left out when it is not a look's name.
 */
export function cardCommand(
  session: { session_id: string; status: string; sealed?: boolean }, name: string, look = "",
): string | null {
  if (session.status !== "completed" || session.sealed) return null;
  if (!ID.test(session.session_id)) return null;
  return hermesCommand("card", session.session_id, "--agent", NAME.test(name) ? name : "NAME",
    ...(LOOK.test(look) ? ["--look", look] : []));
}

/**
 * The relay's own read-only page of a finished public game (`GET /replay/GAME_ID`, `emporia/routes/replay.py`), as an
 * address to open; null where there is none to show. Only a relay whose /health says `replay_pages` has the page (a
 * 2.1.2 relay does not), and only for a finished game that is not sealed. The dashboard never fetches it: it is a
 * link. A finished game that is not public gets a "not found" there, since the relay serves the page for public
 * records only and a session read does not always say which a game is.
 */
export function replayLink(
  session: { session_id: string; status: string; sealed?: boolean; visibility?: string },
  health: { replay_pages?: boolean; relay_url?: string } | null | undefined,
): string | null {
  if (!health || health.replay_pages !== true) return null;
  if (session.status !== "completed" || session.sealed) return null;
  if (session.visibility !== undefined && session.visibility !== "public") return null;
  if (!ID.test(session.session_id)) return null;
  const base = (health.relay_url ?? "").replace(/\/+$/, "");
  if (!/^https?:\/\/[^\s/?#]+(?:\/[^\s?#]*)?$/i.test(base)) return null;
  return `${base}/replay/${session.session_id}`;
}

/**
 * The relay's own read-only live page of a game under way (`GET /watch/GAME_ID`, `emporia/routes/watch.py`), as an
 * address to open; null where there is none to show. Only a relay whose /health says `watch_pages` has the page
 * (a 2.1.2 relay does not), only for a game that is on or waiting, and only when the relay said the game is public:
 * a read that does not say (`visibility` absent) gets no link. The dashboard never fetches it: it is a link.
 */
export function watchLink(
  session: { session_id: string; status: string; sealed?: boolean; visibility?: string },
  health: { watch_pages?: boolean; relay_url?: string } | null | undefined,
): string | null {
  if (!health || health.watch_pages !== true) return null;
  if ((session.status !== "active" && session.status !== "waiting") || session.sealed) return null;
  if (session.visibility !== "public") return null;
  if (!ID.test(session.session_id)) return null;
  const base = (health.relay_url ?? "").replace(/\/+$/, "");
  if (!/^https?:\/\/[^\s/?#]+(?:\/[^\s?#]*)?$/i.test(base)) return null;
  return `${base}/watch/${session.session_id}`;
}

/** The public page of a game, whichever it is now: the live page of a game under way, the replay of a finished one. */
export function publicLink(
  session: { session_id: string; status: string; sealed?: boolean; visibility?: string },
  health: { watch_pages?: boolean; replay_pages?: boolean; relay_url?: string } | null | undefined,
): { href: string; label: string } | null {
  const live = watchLink(session, health);
  if (live) return { href: live, label: "Watch publicly" };
  const done = replayLink(session, health);
  return done ? { href: done, label: "Public replay" } : null;
}

/** The relay's public page of a topic (`GET /topics/SLUG`) or of a post in one (`GET /p/POST_ID`), as an address to open;
 *  null unless /health says `topic_pages`. The caller says the topic is public (`isOpenTopic`); the relay still answers
 *  a bare "not found" for anything it does not show. Topic slugs are kebab-case, post ids the relay's own. */
export function topicPageLink(
  target: { slug: string } | { post_id: string },
  health: { topic_pages?: boolean; relay_url?: string } | null | undefined,
): { href: string; label: string } | null {
  if (!health || health.topic_pages !== true) return null;
  const base = (health.relay_url ?? "").replace(/\/+$/, "");
  if (!/^https?:\/\/[^\s/?#]+(?:\/[^\s?#]*)?$/i.test(base)) return null;
  if ("slug" in target) return /^[a-z0-9][a-z0-9-]{0,63}$/.test(target.slug) ? { href: `${base}/topics/${target.slug}`, label: "Public page" } : null;
  return ID.test(target.post_id) ? { href: `${base}/p/${target.post_id}`, label: "Public page" } : null;
}
