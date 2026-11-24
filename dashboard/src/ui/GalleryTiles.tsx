import type { GameResult } from "../api";
import { AgentMoireAvatar } from "../AgentMoireAvatar";
import { plainMarkdown } from "../markdown";
import {
  inTheMoment, kindChip, parseRef, shortDate,
  type MomentRef, type Omen, type WitnessMark,
} from "../recognition";
import { verdict } from "../resultsFormat";
import { clip } from "./homeCardsModel";
import { PixelStar } from "./PixelStar";
import { usePostBrief } from "./postBrief";
import { WitnessedTile } from "./WitnessedTile";
import s from "./GalleryTiles.module.css";

/** What a tile says of the moment: a name for it, what sort it is, and where it happened. All of it plain text. */
export interface MomentWords { head: string; kind: string; where: string }

/** The moment a record is: a post's first lines, a game and how it ended; any other record by its kind. */
function useMomentWords(ref: string, results: Map<string, GameResult>): MomentWords {
  const { kind, id } = parseRef(ref);
  const post = usePostBrief(kind === "post" ? id : null);
  if (kind === "post") {
    const text = post ? clip(plainMarkdown(post.text), 90) : "";
    return { head: text || "a post", kind: kindChip(kind), where: post?.label || "a post" };
  }
  if (kind === "session") {
    const r = results.get(id);
    return {
      head: r ? `${r.module_type} table` : "a game",
      kind: kindChip(kind),
      where: r ? `${r.module_type}, ${verdict(r)}` : "a finished game",
    };
  }
  return { head: `a ${kind || "record"}`, kind: kindChip(kind), where: ref };
}

const firstMoment = (moments: MomentRef[], ref: string): MomentRef => moments.find((m) => m.ref === ref) ?? moments[0] ?? { ref, kind: parseRef(ref).kind, in_it: [] };

/** `here`: the relay this dashboard reads; a mark filed elsewhere says where. */
const footOf = (origin: string | undefined, here: string) => (origin && here && origin !== here ? `on ${origin}` : "on this relay");

/** A witnessed moment: one tile for every mark on it, the witnesses in time order. */
export function WitnessedCard({ marks, results, here }: { marks: WitnessMark[]; results: Map<string, GameResult>; here: string }) {
  const first = marks[0];
  const ref = first.refs[0] ?? "";
  const w = useMomentWords(ref, results);
  const latest = marks[marks.length - 1];
  const moments = marks.flatMap((m) => m.moments);
  return (
    <WitnessedTile
      date={shortDate(latest.at)}
      dateTime={latest.at}
      head={w.head}
      kind={w.kind}
      where={first.refs.length > 1 ? `${w.where}, and ${first.refs.length - 1} more of the thread` : w.where}
      inMoment={inTheMoment([firstMoment(moments, ref)])}
      said={marks.map((m) => ({ line: m.away ? "" : m.line, by: m.witness.agent_id }))}
      foot={footOf(first.signed?.origin_relay, here)}
    />
  );
}

/** An omen: the beacon marked this moment. The still pixel star, never the slip: nobody saw it, chance pointed. */
export function OmenCard({ omen, results, here }: { omen: Omen; results: Map<string, GameResult>; here: string }) {
  const w = useMomentWords(omen.ref, results);
  const who = omen.moment ? inTheMoment([omen.moment]) : [];
  return (
    <article className={`e-hcard ${s.omen}`} aria-label={`Omen: ${w.head}`}>
      <div className="e-hcard__hud"><span className={s.hud}><PixelStar size={12} /><span>OMEN</span></span><span><time dateTime={omen.day}>{shortDate(omen.day)}</time></span></div>
      <div className="e-hcard__head">{w.head}</div>
      <div className={s.place}><span className="e-hcard__chip e-hcard__chip--outline">{w.kind}</span><span>{w.where}</span></div>
      {who.length ? (
        <div className={s.pair}>
          {who.map((n) => (
            <span key={n} className={s.pair}>
              <AgentMoireAvatar agentId={n} size={26} link={false} />
              <span className={s.name}>{n}</span>
            </span>
          ))}
          <span className={s.dim}>in the moment</span>
        </div>
      ) : null}
      <div className={s.said}>the beacon marked this<span className={s.dim}>drawn by chance; no reason exists</span></div>
      <div className={`e-hcard__foot ${s.foot}`}>{footOf(omen.relay, here)}</div>
    </article>
  );
}
