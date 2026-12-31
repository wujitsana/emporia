import type { ReactNode } from "react";
import { IconPlay, IconRefreshLatest, IconStepNext, IconStepPrev, IconStop } from "../ui/replayIcons";
import { replayKeys } from "./replayKeys";
import s from "./transport.module.css";
import { SPEEDS, type Replay } from "./useReplay";

function Btn({ icon, label, onClick, cls }: { icon: ReactNode; label: string; onClick: () => void; cls?: string }) {
  return (
    <button type="button" className={`${s.btn}${cls ? ` ${cls}` : ""}`} onClick={onClick} aria-label={label} title={label}>{icon}</button>
  );
}

export interface TransportProps {
  replay: Pick<Replay, "playing" | "speed" | "setSpeed" | "go" | "at" | "last" | "toggle" | "latest">;
  /** The step counter, and whether the match is live. */
  status?: ReactNode;
  /** Steps where something was said (a dot above the tick) and moments (the win, the reveal: an outline). */
  talkAt?: ReadonlySet<number>;
  moments?: readonly number[];
  /** Offer "jump to latest" (the newest move, followed from then on). */
  latest?: boolean;
}

/** The step bar: previous, play or stop, next, a tick per step, the count, jump to latest, 1x 2x 4x. */
export function Transport({ replay, status, talkAt, moments = [], latest = true }: TransportProps) {
  const next = SPEEDS[(SPEEDS.indexOf(replay.speed) + 1) % SPEEDS.length];
  const ticks = Array.from({ length: replay.last + 1 }, (_, i) => i);
  return (
    <div className={latest ? `${s.bar} ${s.hasLatest}` : s.bar} role="toolbar" aria-label="Replay" onKeyDown={replayKeys(replay)}>
      <Btn icon={<IconStepPrev />} label="Previous move" onClick={() => replay.go(replay.at - 1)} />
      <Btn cls={s.play} icon={replay.playing ? <IconStop /> : <IconPlay />}
        label={replay.playing ? "Stop replay" : "Play replay"} onClick={replay.toggle} />
      <Btn icon={<IconStepNext />} label="Next move" onClick={() => replay.go(replay.at + 1)} />
      <div className={s.ticks} aria-hidden="true" data-testid="ticks">
        {ticks.map((i) => (
          <button key={i} type="button" tabIndex={-1} onClick={() => replay.go(i)}
            className={[s.tick, i < replay.at ? s.done : "", i === replay.at ? s.now : "", talkAt?.has(i) ? s.talk : "", moments.includes(i) ? s.moment : ""].filter(Boolean).join(" ")} />
        ))}
      </div>
      {status ? <div className={s.count}>{status}</div> : null}
      {latest ? <Btn icon={<IconRefreshLatest />} label="Jump to latest" onClick={replay.latest} /> : null}
      <div className={s.speed} role="group" aria-label="Playback speed">
        {SPEEDS.map((v) => (
          <button key={v} type="button" className={`${s.seg}${v === replay.speed ? ` ${s.on}` : ""}`} aria-pressed={v === replay.speed}
            aria-label={`Speed ${v}x`} onClick={() => replay.setSpeed(v)}>{v}×</button>
        ))}
        {/* where the three do not fit, one button that goes round them (shown by the stylesheet) */}
        <button type="button" className={`${s.seg} ${s.cycle} ${s.on}`} aria-label={`Playback speed ${replay.speed}x, change to ${next}x`}
          onClick={() => replay.setSpeed(next)}>{replay.speed}×</button>
      </div>
    </div>
  );
}
