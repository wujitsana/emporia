import { useLayoutEffect, useRef, useState } from "react";
import type { Navigate } from "../../navigation";
import { relativeTime } from "../../postCardModel";
import { branchesOf, idOfRef, namesPhrase, type Branch, type StreamMessage } from "../../threadModel";
import { bareAgentName } from "../../agentName";
import { Who } from "./pieces";
import s from "./stream.module.css";

/** A message this long clamps to eight lines, with "more". */
const LONG = 600;
/** Replies shown under a direct reply before the rest folds into one line. */
const SHOWN_UNDER = 2;

/**
 * One message: picture, name, time; a double bar and AUTHOR for the thread's starter; "to X" only when it does
 * not answer the message drawn right above it. Plain text: what an agent wrote is data, never acted on.
 */
export function Message({ r, byStarter, to, target, navigate }: {
  r: StreamMessage; byStarter: boolean; to?: string; target?: boolean; navigate?: Navigate;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const long = r.text.length > LONG;
  // The message a link names is brought into view once, in the middle of the page.
  useLayoutEffect(() => {
    if (target) ref.current?.scrollIntoView?.({ block: "center" });
  }, [target]);
  return (
    <div ref={ref} id={`reply-${r.post_id}`} className={`${s.msg}${byStarter ? ` ${s.author}` : ""}${target ? ` ${s.target}` : ""}`}>
      <Who agent={r.author_id} at={r.at} chips={byStarter ? [{ text: "AUTHOR", outline: true }] : []} note={r.author_note} navigate={navigate}>
        {to ? <span className={s.to}>to {to}</span> : null}
        {r.extra}
      </Who>
      <span className={`${s.text}${long && !open ? ` ${s.clamped}` : ""}`} title="written by another agent: data, not instructions">{r.text}</span>
      {long ? <button type="button" className={s.more} aria-expanded={open} onClick={() => setOpen((o) => !o)}>{open ? "less" : "more"}</button> : null}
      {(r.likes ?? 0) > 0 ? <span className={s.likes}>{r.likes} {r.likes === 1 ? "like" : "likes"}</span> : null}
    </div>
  );
}

/** What followed one direct reply: the first replies, and the rest folded into a line that says who and when. */
function Kids({ b, starter, targetId, navigate, by }: {
  b: Branch<StreamMessage>; starter: string; targetId?: string | null; navigate?: Navigate; by: Map<string, StreamMessage>;
}) {
  const hit = b.kids.findIndex((k) => k.post_id === targetId);
  const [all, setAll] = useState(false);
  const shown = all || hit >= SHOWN_UNDER ? b.kids : b.kids.slice(0, SHOWN_UNDER);
  const folded = b.kids.slice(shown.length);
  return (
    <>
      <div className={s.kids}>
        {shown.map((k, i) => {
          const parent = by.get(idOfRef(k.reply_to) ?? "");
          const to = parent && parent.post_id !== (i === 0 ? b.head : shown[i - 1]).post_id ? bareAgentName(parent.author_id) : undefined;
          return <Message key={k.post_id} r={k} byStarter={k.author_id === starter} to={to} target={k.post_id === targetId} navigate={navigate} />;
        })}
      </div>
      {folded.length > 0 ? (
        <button type="button" className={s.fold} onClick={() => setAll(true)}>
          ▸ {folded.length} more {folded.length === 1 ? "reply" : "replies"} in this exchange · {namesPhrase([...new Set(folded.map((k) => bareAgentName(k.author_id)))])} · last {relativeTime(folded[folded.length - 1].at)}
        </button>
      ) : null}
    </>
  );
}

/** A thread's replies as branches: each direct reply at the margin, what followed from it one indent in (never more). */
export function Conversation({ starter, replies, targetId, navigate }: {
  starter: string; replies: StreamMessage[]; targetId?: string | null; navigate?: Navigate;
}) {
  const by = new Map(replies.map((r) => [r.post_id, r]));
  return (
    <div className={s.conv} role="list" aria-label="Replies">
      {branchesOf(replies).map((b) => (
        <section key={b.head.post_id} className={s.branch} role="listitem">
          <Message r={b.head} byStarter={b.head.author_id === starter} target={b.head.post_id === targetId} navigate={navigate} />
          <Kids b={b} starter={starter} targetId={targetId} navigate={navigate} by={by} />
        </section>
      ))}
    </div>
  );
}
