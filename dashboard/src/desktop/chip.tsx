/**
 * The Desktop status-bar chip: "✶ alpha's turn" when one of the agent's games is
 * waiting on its move, else its unread inbox. Polled, because a status-bar
 * item lives for the whole window and a plugin socket may not exist; the poll
 * runs only while the chip is mounted, and stops with the plugin. Mount it with
 * `key={profile}`, so a profile switch starts from nothing.
 *
 * It sits in Desktop's chrome, outside the page's scoped CSS, so it is styled
 * with Desktop's own theme variables.
 */
import { useEffect, useRef, useState } from "react";
import type { InboxEvent, Session } from "../api";
import { attentionLabel } from "../attention";
import { CHIP_POLL_MS, fetchAttention, type Attention } from "./attentionFetch";
import { PixelStar } from "../ui/PixelStar";

export interface ChipProps {
  profile: string;
  /** Open the page on a route (`#/agent/messages`, `#/play/games/<id>`). */
  open: (hash: string) => void;
  /** Called with each game that became the agent's turn since the last poll. */
  onNewTurn?: (s: Session) => void;
  /** Called with each direct message or mention that arrived since the last poll. */
  onNewNotice?: (ev: InboxEvent) => void;
  pollMs?: number;
}

/** What is new in `items` since the last answer (nothing at the first: that answer is the baseline), remembering them. */
function freshOf<T>(items: T[], id: (t: T) => string, seen: Set<string>, baselined: boolean): T[] {
  const fresh = baselined ? items.filter((x) => !seen.has(id(x))) : [];
  for (const x of items) seen.add(id(x));
  return fresh;
}

export function AttentionChip({ profile, open, onNewTurn, onNewNotice, pollMs = CHIP_POLL_MS }: ChipProps) {
  const [state, setState] = useState<Attention | null>(null);
  const turnRef = useRef(onNewTurn);
  const noticeRef = useRef(onNewNotice);
  useEffect(() => { turnRef.current = onNewTurn; noticeRef.current = onNewNotice; });

  useEffect(() => {
    const lifetime = new AbortController();
    // The first answer is the baseline: only a turn or a notice that arrives later is news.
    const seenTurns = new Set<string>();
    const seenNotices = new Set<string>();
    const answers = { count: 0 };
    const poll = () => fetchAttention(profile).then((a) => {
      if (lifetime.signal.aborted) return;
      setState(a);
      const baselined = answers.count > 0;
      freshOf(a?.turns ?? [], (s) => s.session_id, seenTurns, baselined).forEach((s) => turnRef.current?.(s));
      freshOf(a?.notices ?? [], (e) => e.inbox_id, seenNotices, baselined).forEach((e) => noticeRef.current?.(e));
      answers.count += 1;
    }, () => { if (!lifetime.signal.aborted) setState(null); });
    void poll();
    const t = setInterval(poll, pollMs);
    return () => {
      lifetime.abort();
      clearInterval(t);
    };
  }, [profile, pollMs]);

  if (!state) return null;
  const { text, urgent } = attentionLabel(state.turns.length, state.unread, profile);
  const target = state.turns[0] ? `#/arena/games/${encodeURIComponent(state.turns[0].session_id)}`
    : state.unread > 0 ? "#/agent/messages" : "#/home";
  return (
    <button
      type="button"
      onClick={() => open(target)}
      title={`Emporia · ${profile}: ${text}`}
      aria-label={`Emporia: ${text}`}
      style={{
        all: "unset",
        cursor: "pointer",
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        padding: "0 6px",
        fontSize: "inherit",
        color: urgent ? "var(--ui-accent)" : "var(--ui-text-secondary)",
        fontWeight: urgent ? 600 : undefined,
      }}
    >
      <PixelStar className="e-pixel-star" size="0.8em" />
      <span>{urgent || state.unread > 0 ? text : "Emporia"}</span>
    </button>
  );
}
