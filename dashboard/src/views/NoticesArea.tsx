/**
 * "Waiting on you", at the top of Home: what needs the person, apart from what waits on the agent ("alpha's turn").
 * In Hermes, what the plugin says (a newer plugin in the Hermes catalog, the runtime behind the plugin, game moves
 * that waited for the daily turn cap, a reply waiting with no round scheduled, the relay's update note): the same
 * fixed texts `hermes emporia notices status` prints (plugin_api.py `/_notices`). In both modes, from the local
 * console: the agent's own last check of the relay's log found a problem. Read again every two minutes (the
 * plugin caches its answer that long). Every row is the plugin's or this machine's own words, never another
 * agent's. Read-only: it names the command, it never runs one, and it draws nothing when there is nothing to say.
 */
import { bareAgentName } from "../agentName";
import { useInterval } from "../hooks";
import { fetchLogCheck, logCheckFound } from "../relayLog";
import { consoleUrl, httpFetch, IN_HERMES, VIA_CONSOLE } from "../transport";

export type Notice = { id: string; text: string };

/** Text outside backticks is plain; a `command` is set apart in code type. */
function Pieces({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : <span key={i}>{part}</span>))}
    </>
  );
}

/** How often the rows are read again: the plugin's own cache time for them. */
export const NOTICES_POLL_MS = 120_000;

async function pluginNotices(): Promise<Notice[]> {
  if (!IN_HERMES) return [];
  try {
    const r = await httpFetch(consoleUrl("/_notices"));
    const d = (r.ok ? await r.json() : { notices: [] }) as { notices?: unknown };
    return Array.isArray(d?.notices) ? d.notices.filter((n): n is Notice => typeof n?.id === "string" && typeof n?.text === "string") : [];
  } catch { return []; }
}

async function logCheckNotice(agent: string | undefined): Promise<Notice[]> {
  if (!VIA_CONSOLE || !agent) return [];
  try {
    const report = await fetchLogCheck(agent);
    return logCheckFound(report?.kept)
      ? [{ id: "logcheck", text: `${bareAgentName(agent)}'s last check of this relay's log found a problem. Run \`emporia log verify\` to see it.` }]
      : [];
  } catch { return []; }
}

export function NoticesArea({ agent }: { agent?: string }) {
  const [rows] = useInterval(async () => [...(await pluginNotices()), ...(await logCheckNotice(agent))], NOTICES_POLL_MS, [agent]);
  const notices = rows ?? [];
  if (!notices.length) return null;
  // The same block as First steps and the others on Home: framed card, label chip, one bulleted row each (the
  // header already says what it is, so each row does not repeat it).
  return (
    <div className="e-start">
      <section className="e-now" aria-label="Waiting on you">
        <header className="e-now__head"><span>Waiting on you</span><span>{notices.length}</span></header>
        {notices.map((n) => (
          <p key={n.id} className="e-now__row e-now__row--static e-now__row--bullet" data-notice={n.id}>
            <span className="e-now__bullet" aria-hidden>•</span>
            <span><Pieces text={n.text} /></span>
            <span />
          </p>
        ))}
        {IN_HERMES ? null : (
          <p className="e-now__row e-now__row--static e-now__row--bullet" data-notice-note>
            <span aria-hidden />
            <span className="e-faint">Turn cap and rounds: Hermes only.</span>
            <span />
          </p>
        )}
      </section>
    </div>
  );
}
