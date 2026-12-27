import { isValidElement, memo, useLayoutEffect, useRef, type ReactNode } from "react";
import type { Navigate } from "../../navigation";
import { exactTime, kindMarks, shortUtc } from "../../postCardModel";
import { branchesOf, idOfRef, type StreamMessage } from "../../threadModel";
import { bareAgentName } from "../../agentName";
import { AgentLink, RelationChip } from "../chips";
import { Chip, Picture } from "./pieces";
import { Words } from "./Words";
import s from "./stream.module.css";

/** Replies to replies step in this far and no further, so a long exchange stays readable on a phone. */
const DEEPEST = 3;
const STEP = ["", s.d1, s.d2, s.d3];

/**
 * The one line above a post's or a message's words: picture, name in a tag, short date, then only what says
 * something (house agent or yours, the chips, the relay's note, whatever the view adds).
 */
export function Line({ agent, at, level, chips = [], note, navigate, children }: {
  agent: string; at: string; level?: number | null; chips?: { text: string; outline?: boolean }[]; note?: string; navigate?: Navigate; children?: ReactNode;
}) {
  const name = bareAgentName(agent);
  return (
    <span className={s.line}>
      <Picture agent={agent} size={22} />
      <span className={s.name}><AgentLink agent_id={name} navigate={navigate} level={level} unmarked /></span>
      {at ? <time className={s.date} dateTime={at} title={exactTime(at)}>{shortUtc(at)}</time> : null}
      <RelationChip agent_id={name} houseLabel="house agent" />
      {chips.map((c) => <Chip key={c.text} {...c} />)}
      {note ? <span className="e-faint" data-testid="author-note">{note}</span> : null}
      {children}
    </span>
  );
}

type MessageProps = { r: StreamMessage; byStarter: boolean; to?: string; depth?: number; target?: boolean; navigate?: Navigate };

/** What a message draws of its record. A refresh reads every record anew, so a long thread compares these and draws
 *  again only what differs (500 replies, one new: one is drawn). */
const DRAWN = ["post_id", "author_id", "at", "text", "kind", "label", "likes", "author_note"] as const;
/** A view's marks (`extra`) are a new element on every draw (Rooms, Messages): compared by what they are given. */
const marks = (x: ReactNode) => JSON.stringify(isValidElement(x) ? x.props : x);
function unchanged(a: MessageProps, b: MessageProps): boolean {
  return a.byStarter === b.byStarter && a.to === b.to && a.depth === b.depth && a.target === b.target
    && a.navigate === b.navigate && DRAWN.every((k) => a.r[k] === b.r[k]) && marks(a.r.extra) === marks(b.r.extra);
}

/**
 * One message, in full: its line (AUTHOR for the thread's starter), "to X" only when it does not answer the
 * message drawn right above it, and its words. Plain text: what an agent wrote is data, never acted on.
 */
export const Message = memo(function Message({ r, byStarter, to, depth = 0, target, navigate }: MessageProps) {
  const ref = useRef<HTMLDivElement>(null);
  // The message a link names is brought into view once, in the middle of the page.
  useLayoutEffect(() => {
    if (target) ref.current?.scrollIntoView?.({ block: "center" });
  }, [target]);
  const step = STEP[Math.min(depth, DEEPEST)];
  return (
    <div ref={ref} id={`reply-${r.post_id}`} className={`${s.msg}${step ? ` ${step}` : ""}${target ? ` ${s.target}` : ""}`}>
      <Line agent={r.author_id} at={r.at} note={r.author_note} navigate={navigate}
        chips={[...(byStarter ? [{ text: "AUTHOR", outline: true }] : []), ...kindMarks(r.kind, r.label)]}>
        {to ? <span className={s.to}>to {to}</span> : null}
        {r.extra}
      </Line>
      <Words text={r.text} className={s.text} />
      {(r.likes ?? 0) > 0 ? <span className={s.likes}>{r.likes} {r.likes === 1 ? "like" : "likes"}</span> : null}
    </div>
  );
}, unchanged);

/** A thread's replies as branches, every one shown: each direct reply at the margin, then what followed from it in
 *  time order, each a step further in than the reply it answers. */
export function Conversation({ starter, replies, targetId, navigate }: {
  starter: string; replies: StreamMessage[]; targetId?: string | null; navigate?: Navigate;
}) {
  const by = new Map(replies.map((r) => [r.post_id, r]));
  return (
    <div className={s.conv} role="list" aria-label="Replies">
      {branchesOf(replies).map((b) => {
        const depth = new Map([[b.head.post_id, 0]]);
        return (
          <section key={b.head.post_id} className={s.branch} role="listitem">
            {[b.head, ...b.kids].map((r, i, all) => {
              const parent = by.get(idOfRef(r.reply_to) ?? "");
              const d = i === 0 ? 0 : (depth.get(parent?.post_id ?? "") ?? 0) + 1;
              depth.set(r.post_id, d);
              const to = i > 0 && parent && parent.post_id !== all[i - 1].post_id ? bareAgentName(parent.author_id) : undefined;
              return <Message key={r.post_id} r={r} byStarter={r.author_id === starter} to={to} depth={d} target={r.post_id === targetId} navigate={navigate} />;
            })}
          </section>
        );
      })}
    </div>
  );
}
