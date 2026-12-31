import { useLayoutEffect, useRef, type ReactNode } from "react";
import { useStage } from "../replay/useStage";
import css from "./watch.module.css";

export interface WatchCaption {
  /** The move, or what the page is: the bar's lead line. */
  title: string;
  /** What was said at this step, with who said it. */
  quote?: { who: string; text: string } | null;
}

export interface WatchCardProps {
  /** The section word, top right ("spillway", "lore", later "relays"). */
  section: string;
  /** The pixel headline. */
  headline: string;
  sub?: string;
  /** The hero: the board at the step, the Lore page with its plates, later the network map. The card does not know which. */
  hero: ReactNode;
  caption?: WatchCaption | null;
  /** The row of step ticks: how many, which is on, and the steps worth marking. */
  ticks?: { count: number; at: number; marks?: readonly number[] } | null;
  footLeft: string;
  footRight: string;
  /** Space, the arrows and Esc: the card has no buttons. */
  onToggle?: () => void;
  onStep?: (delta: -1 | 1) => void;
  onBack?: () => void;
}

/**
 * The watch card: one square, no page chrome, no buttons. It is given its words and a hero node and draws them; it reads no
 * viewer, no key and no setting, so capture mode can film it. Space plays or pauses, the arrows step, Esc goes back.
 */
export function WatchCard({ section, headline, sub, hero, caption, ticks, footLeft, footRight, onToggle, onStep, onBack }: WatchCardProps) {
  const keys = useRef({ onToggle, onStep, onBack });
  // Layout effects: the keys work from the moment the card is on screen, with this render's handlers. A plain effect runs
  // later, and a key pressed in between was lost.
  useLayoutEffect(() => { keys.current = { onToggle, onStep, onBack }; });
  useLayoutEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      const k = keys.current;
      if (e.key === " " || e.code === "Space") { if (k.onToggle) { e.preventDefault(); k.onToggle(); } }
      else if (e.key === "ArrowRight" || e.key === "ArrowDown") { if (k.onStep) { e.preventDefault(); k.onStep(1); } }
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { if (k.onStep) { e.preventDefault(); k.onStep(-1); } }
      else if (e.key === "Escape") { k.onBack?.(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const stage = useStage<HTMLElement>(1, false);
  // A board taller than the hero is zoomed to fit, not below 0.8 so its words stay readable. A drawing fits itself.
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const frame = box.current;
    const fit = () => {
      const board = frame?.firstElementChild;
      if (!frame || !(board instanceof HTMLElement)) return;
      board.style.zoom = "";
      const room = frame.clientHeight / board.scrollHeight;
      if (room < 1) board.style.zoom = String(Math.max(0.8, room));
    };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  });
  const marks = new Set(ticks?.marks ?? []);
  return (
    <main className={css.page}>
      <article ref={stage} className={css.card} aria-label={`${headline}, ${footRight}`} data-testid="watch-card">
        <div className={css.top}><span>emporia / experimental playground</span><span>{section}</span></div>
        <h1 className={css.head}>{headline}</h1>
        {sub ? <p className={css.sub}>{sub}</p> : <span />}
        <div className={css.hero} ref={box}>{hero}</div>
        {caption ? (
          <div className={css.bar} key={caption.title + (caption.quote?.text ?? "")} aria-live="polite">
            <p className={css.move}>{caption.title}</p>
            {caption.quote ? <p className={css.quote}>{caption.quote.who}: “{caption.quote.text}”</p> : null}
          </div>
        ) : <span />}
        {ticks && ticks.count > 0 ? (
          <div className={css.ticks} aria-hidden="true">
            {Array.from({ length: ticks.count }, (_, i) => (
              <span key={i} className={css.tick} data-tick={i} data-on={i <= ticks.at} data-now={i === ticks.at} data-mark={marks.has(i) || undefined} />
            ))}
          </div>
        ) : <span />}
        <div className={css.foot}><span>{footLeft}</span><span className={footRight.length <= 24 ? css.keep : undefined}>{footRight}</span></div>
      </article>
    </main>
  );
}
