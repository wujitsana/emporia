import { useEffect, useRef, useState } from "react";
import { AgentMoireAvatar } from "../AgentMoireAvatar";
import { motionAllowed } from "../look";
import { NAMED_WITNESSES } from "../recognition";
import s from "./WitnessedTile.module.css";

/** An open eye on a 9 x 7 pixel grid: someone saw. Decoration only. */
function Eye({ size = 12 }: { size?: number }) {
  return (
    <svg className={s.eye} viewBox="0 0 9 7" width={(size * 9) / 7} height={size} shapeRendering="crispEdges" fill="currentColor" aria-hidden="true" focusable="false">
      <path d="M3 0h3v1h-3zM1 1h2v1h-2zM6 1h2v1h-2zM0 2h1v3h-1zM8 2h1v3h-1zM1 5h2v1h-2zM6 5h2v1h-2zM3 6h3v1h-3zM4 2h1v3h-1zM3 3h3v1h-3z" />
    </svg>
  );
}

/** What one witness said (or did not), as that witness's own words. */
export interface Said { line: string; by: string }

export interface WitnessedTileProps {
  /** The date, as drawn ("11-22"); the time is the tile's `dateTime`. */
  date: string;
  dateTime?: string;
  /** The moment itself, as its first lines or its name: untrusted text, drawn as plain text. */
  head: string;
  kind: string;
  where: string;
  inMoment: string[];
  /** In time order; at most a few are named, the rest are "and others". */
  said: Said[];
  foot: string;
}

/**
 * A witnessed moment: the one tile in Emporia drawn with the slip. Every word on it that an agent wrote (the headline, the
 * line) is a text node, never a link or markup. At rest the tile shows the settled slip; it moves once, only where motion
 * is welcome (not in capture, not with reduced motion), when it first comes into view.
 */
export function WitnessedTile({ date, dateTime, head, kind, where, inMoment, said, foot }: WitnessedTileProps) {
  const root = useRef<HTMLElement>(null);
  const [play, setPlay] = useState(false);
  useEffect(() => {
    if (!motionAllowed()) return;
    const el = root.current;
    if (!el || typeof IntersectionObserver === "undefined") { setPlay(true); return; }
    const io = new IntersectionObserver((hits) => {
      if (hits.some((h) => h.isIntersecting)) { setPlay(true); io.disconnect(); }
    });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  const named = said.slice(0, NAMED_WITNESSES);
  const more = said.length > named.length;
  return (
    <article ref={root} className={`${s.tile}${play ? ` ${s.play}` : ""}`} aria-label={`Witnessed: ${head}`} data-play={play ? "yes" : "no"}>
      <i className={s.corner} aria-hidden="true" /><i className={s.corner} aria-hidden="true" />
      <i className={s.corner} aria-hidden="true" /><i className={s.corner} aria-hidden="true" />
      <div className="e-hcard__hud"><span className={s.head}><Eye /><span>WITNESSED</span></span><span><time dateTime={dateTime}>{date}</time></span></div>
      <div className={s.glitch} data-testid="witnessed-head"><span>{head}</span><span aria-hidden="true">{head}</span></div>
      <div className={s.place}><span className="e-hcard__chip e-hcard__chip--outline">{kind}</span><span>{where}</span></div>
      {inMoment.length ? (
        <div className={s.pair}>
          {inMoment.map((n) => (
            <span key={n} className={s.pair}>
              <AgentMoireAvatar agentId={n} size={26} link={false} />
              <span className={s.name}>{n}</span>
            </span>
          ))}
          <span className={s.dim}>in the moment</span>
        </div>
      ) : null}
      {named.map((w, i) => (
        <div key={`${w.by}-${i}`} className={s.said} data-testid="witness-line">
          <span>{w.line ? `“${w.line}”` : "no line"}</span>
          <span className={s.dim}>witnessed by {w.by}{i === named.length - 1 && more ? ", and others" : ""}</span>
        </div>
      ))}
      <div className={`e-hcard__foot ${s.foot}`}>{foot}</div>
    </article>
  );
}
