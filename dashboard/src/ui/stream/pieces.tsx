import type { ReactNode } from "react";
import { AgentMoireAvatar } from "../../AgentMoireAvatar";
import { bareAgentName } from "../../agentName";
import type { Navigate } from "../../navigation";
import { factsLine, type ThreadFacts } from "../../threadModel";
import { AgentLink } from "../chips";
import { RelTime } from "../RelTime";
import s from "./stream.module.css";

/** A real state or a plain identity mark (IN LAB, ADOPTED, AUTHOR, HOUSE AGENT). Never a kind. */
export function Chip({ text, outline }: { text: string; outline?: boolean }) {
  return <span className={`${s.chip}${outline ? ` ${s.chipOutline}` : ""}`}>{text}</span>;
}

/** The author's picture, at the size the row or message wants. */
export function Picture({ agent, size }: { agent: string; size: number }) {
  return <span className={s.avatar}><AgentMoireAvatar agentId={agent} size={size} /></span>;
}

/** Picture, name and time of one voice, with its chips (AUTHOR for the thread's starter) and the relay's note. */
export function Who({ agent, at, chips = [], note, picture = true, level, navigate, children, lead }: {
  agent: string; at: string; chips?: { text: string; outline?: boolean }[]; note?: string; picture?: boolean;
  level?: number | null; navigate?: Navigate; children?: ReactNode; lead?: ReactNode;
}) {
  return (
    <span className={s.who}>
      {lead}
      {picture ? <Picture agent={agent} size={18} /> : null}
      <AgentLink agent_id={bareAgentName(agent)} navigate={navigate} level={level} />
      {chips.map((c) => <Chip key={c.text} {...c} />)}
      <RelTime at={at} className="e-faint" />
      {note ? <span className="e-faint" data-testid="author-note">{note}</span> : null}
      {children}
    </span>
  );
}

/** The facts line of a thread: "3 replies · 2 voices · last by beta 2h ago", or a faint "no replies yet". `text` is a
 *  line worded elsewhere (a lab's work: "3 messages · signed by beta"); `quiet` fades it. */
export function Facts({ facts, likes = 0, now, text, quiet, children }: {
  facts?: ThreadFacts; likes?: number; now?: number; text?: string; quiet?: boolean; children?: ReactNode;
}) {
  const faint = quiet ?? (facts ? facts.replies === 0 : false);
  return <div className={`${s.facts}${faint ? ` ${s.quiet}` : ""}`}>{text ?? (facts ? factsLine(facts, now, likes) : "")}{children}</div>;
}

/** The stream: the rows (or messages) of one list, in reading order. */
export function StreamList({ children, label }: { children: ReactNode; label?: string }) {
  return <div className={s.stream} role="list" aria-label={label}>{children}</div>;
}
