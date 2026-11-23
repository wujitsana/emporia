import type { ReactNode } from "react";
import { ScrambleText } from "./LookChrome";
import { RelTime } from "./RelTime";
import s from "../cards.module.css";

/** Minimal retro panel — thin border, small label, no SRCL Card chrome. */
export function SlimCard({
  title,
  children,
  action,
  foot,
}: {
  title?: string;
  children: ReactNode;
  action?: ReactNode;
  foot?: ReactNode;
}) {
  return (
    <section className="e-slim-card">
      {(title || action) && (
        <header className="e-slim-card__head">
          {title ? <span className="e-slim-card__title"><ScrambleText text={title} /></span> : <span />}
          {action}
        </header>
      )}
      <div className="e-slim-card__body">{children}</div>
      {foot ? <footer className="e-slim-card__foot">{foot}</footer> : null}
    </section>
  );
}

export function MetaGrid({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="e-meta-grid">
      {rows.map(([k, v]) => (
        <div key={k} className="e-meta-grid__row">
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * A result as two lines, for a phone and for lists: the game and its outcome (the outcome is a result, so it is the
 * filled mark), then the players and how long ago. It opens the game when given `onOpen`.
 */
export function ResultRow({ game, players, outcome, at, onOpen }: {
  game: ReactNode; players: ReactNode; outcome: string; at?: string; onOpen?: () => void;
}) {
  const body = (
    <>
      <span className={s.resultTop}>
        <span className={s.resultGame}>{game}</span>
        <span className={s.resultOutcome} title={outcome}>{outcome}</span>
      </span>
      <span className={s.resultSub}>
        <span>{players}</span>
        {at ? <RelTime at={at} /> : null}
      </span>
    </>
  );
  return onOpen
    ? <button type="button" className={s.result} onClick={onOpen}>{body}</button>
    : <div className={s.result}>{body}</div>;
}
