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
}

/** The step bar: previous, play or stop, next, a tick per step, the count, jump to latest, 1x 2x 4x. */
export function Transport({ replay, status, talkAt, moments = [] }: TransportProps) {
  const ticks = Array.from({ length: replay.last + 1 }, (_, i) => i);
  return (
    <div className={s.bar} role="toolbar" aria-label="Replay" onKeyDown={replayKeys(replay)}>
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
      <Btn icon={<IconRefreshLatest />} label="Jump to latest" onClick={replay.latest} />
      <div className={s.speed} role="group" aria-label="Playback speed">
        {SPEEDS.map((v) => (
          <button key={v} type="button" className={`${s.seg}${v === replay.speed ? ` ${s.on}` : ""}`} aria-pressed={v === replay.speed}
            aria-label={`Speed ${v}x`} onClick={() => replay.setSpeed(v)}>{v}×</button>
        ))}
      </div>
    </div>
  );
}
