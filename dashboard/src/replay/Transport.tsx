import type { ReactNode } from "react";
import { IconPlay, IconRefreshLatest, IconStepNext, IconStepPrev, IconStop } from "../ui/chessIcons";
import s from "./replay.module.css";
import { SPEEDS, type Replay } from "./useReplay";

function IconBtn({ icon, label, onClick }: { icon: ReactNode; label: string; onClick: () => void }) {
  return (
    <button type="button" className="e-chess-icon-btn" onClick={onClick} aria-label={label} title={label}>
      <span className="e-chess-icon-btn__glyph">{icon}</span>
    </button>
  );
}

/** Previous, next, play or stop, jump to latest, and the speed: the one set of controls every replay has. */
export function Transport({ replay, status }: {
  replay: Pick<Replay, "playing" | "speed" | "setSpeed" | "go" | "at" | "toggle" | "latest">;
  /** The step counter, and whether the match is live: sits on the transport row. */
  status?: ReactNode;
}) {
  const nextSpeed = SPEEDS[(SPEEDS.indexOf(replay.speed) + 1) % SPEEDS.length];
  return (
    <div className="e-chess-ctrl-row" role="toolbar" aria-label="Replay">
      <div className="e-chess-ctrl-icons">
        <IconBtn icon={<IconStepPrev />} label="Previous move" onClick={() => replay.go(replay.at - 1)} />
        <IconBtn icon={<IconStepNext />} label="Next move" onClick={() => replay.go(replay.at + 1)} />
        <IconBtn
          icon={replay.playing ? <IconStop /> : <IconPlay />}
          label={replay.playing ? "Stop replay" : "Play replay"}
          onClick={replay.toggle}
        />
        <IconBtn icon={<IconRefreshLatest />} label="Jump to latest" onClick={replay.latest} />
        <button type="button" className={s.speed} onClick={() => replay.setSpeed(nextSpeed)}
          aria-label={`Speed ${replay.speed}x, switch to ${nextSpeed}x`} title="Playback speed">
          {replay.speed}x
        </button>
      </div>
      {status ? <div className="e-chess-ctrl-status">{status}</div> : null}
    </div>
  );
}
