/**
 * One Home block ("Needs alpha", "alpha today", "On this relay"): the 2.1.0 section head, an optional plain line
 * under it, then its cards. It only displays.
 */
import type { ReactNode } from "react";
import s from "../home.module.css";
import { SectionHead } from "./HomeCards";

export function HomeBlock({ title, note, quiet, children }: {
  title: string;
  /** A plain line under the head (the relay's facts): its own line, so it wraps on a phone instead of crowding the head. */
  note?: string;
  /** The one line shown when the block has nothing. */
  quiet: string;
  children?: ReactNode;
}) {
  return (
    <section className={s.block} aria-label={title}>
      <SectionHead title={title} />
      {note ? <p className={s.note}>{note}</p> : null}
      {children ?? <p className={s.quiet}>{quiet}</p>}
    </section>
  );
}
