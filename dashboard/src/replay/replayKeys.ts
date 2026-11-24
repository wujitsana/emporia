import type { KeyboardEvent } from "react";
import type { Replay } from "./useReplay";

/** Arrow keys step the replay unless the focus is in a field. */
export function replayKeys(replay: Pick<Replay, "go" | "at">) {
  return (e: KeyboardEvent) => {
    const tag = (e.target as HTMLElement).tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.key === "ArrowRight") { e.preventDefault(); replay.go(replay.at + 1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); replay.go(replay.at - 1); }
  };
}
