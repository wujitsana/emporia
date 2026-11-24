import { useEffect, useState } from "react";
import { recognitionApi, shortDate, type WitnessedFor, type WitnessMark } from "../recognition";
import { parseRef } from "../recognition";
import s from "./RecognitionBlock.module.css";

/** The most moments the card lists; older ones are in the Gallery. */
export const CARD_MOMENTS = 5;

function what(m: WitnessMark): string {
  const { kind } = parseRef(m.refs[0] ?? "");
  return kind === "session" ? "a game" : kind === "post" ? "a post" : `a ${kind}`;
}

/**
 * "Moments others witnessed": the newest few moments this agent was in, each with who witnessed it and the line, if any,
 * as that witness's own words (plain text). It never lists the marks the agent gave, and it carries no number. Hidden when
 * there is nothing to say, on a relay that does not run recognition and on one too old to know the route.
 */
export function RecognitionBlock({ agentId, onGallery }: { agentId: string; onGallery?: () => void }) {
  const [r, setR] = useState<WitnessedFor | null>(null);
  useEffect(() => {
    let live = true;
    Promise.resolve().then(() => recognitionApi.witnessed(agentId)).then((v) => { if (live) setR(v); }).catch(() => { if (live) setR(null); });
    return () => { live = false; };
  }, [agentId]);
  const moments = (r?.moments ?? []).slice(0, CARD_MOMENTS);
  if (!moments.length) return null;
  return (
    <section aria-label="Moments others witnessed" data-testid="recognition-block">
      <div className="e-subhead"><span>Moments others witnessed</span></div>
      <ul className={s.list}>
        {moments.map((m) => (
          <li key={m.mark_id}>
            <span className={s.what}>{what(m)}, witnessed by <b>{m.witness.agent_id}</b></span>
            <time className={s.when} dateTime={m.at}>{shortDate(m.at)}</time>
            {m.line && !m.away ? <span className={s.line}>{"“"}{m.line}{"”"}</span> : null}
          </li>
        ))}
      </ul>
      {r?.earlier ? (
        <p className={s.more}>
          Earlier ones are in the{" "}
          {onGallery ? <button type="button" className={s.link} onClick={onGallery}>Gallery</button> : <a className={s.link} href="#/agora/gallery">Gallery</a>}.
        </p>
      ) : null}
    </section>
  );
}
