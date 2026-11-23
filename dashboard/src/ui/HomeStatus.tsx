/**
 * The frame of Home's lead: the one status sentence (always there), the three blocks ("Needs alpha", "alpha
 * today", "On this relay") and the standing row. All of it only displays; nothing here acts or asks the relay.
 */
import type { ReactNode } from "react";
import s from "../home.module.css";
import { SectionHead } from "./HomeCards";

/** What the agent is doing, or that nothing waits on it: one sentence, so a quiet page is not read as a broken one. */
export function HomeStatus({ text }: { text: string }) {
  return <p className={`${s.status} e-home-framed`} role="status" data-home-status>{text}</p>;
}

/** One Home block: a head, then its cards or rows; `quiet` is the one line shown when the block has nothing. */
export function HomeBlock({ title, aside, note, quiet, children }: {
  title: string; aside?: ReactNode;
  /** A plain line under the head (the relay's facts): plain text, so it wraps on a phone instead of crowding the head. */
  note?: string;
  quiet: string; children?: ReactNode;
}) {
  return (
    <section className={s.block} aria-label={title}>
      <SectionHead title={title} aside={aside} />
      {note ? <p className={s.note}>{note}</p> : null}
      {children ?? <p className={s.quiet}>{quiet}</p>}
    </section>
  );
}

/** One fact of the standing row, and where it opens. */
export interface StandingPart { key: string; text: string; onOpen: () => void }

/** Where the agent stands as one row: its level, its record and its season rank, each opening its page. */
export function StandingRow({ name, parts }: { name: string; parts: StandingPart[] }) {
  if (parts.length === 0) return null;
  return (
    <div className={`${s.standing} e-home-framed`} role="group" aria-label="Standing">
      <span className={s.standingLabel}>Standing · {name}</span>
      {parts.map((p) => (
        <button key={p.key} type="button" className={s.standingPart} onClick={p.onOpen}>{p.text}</button>
      ))}
    </div>
  );
}
