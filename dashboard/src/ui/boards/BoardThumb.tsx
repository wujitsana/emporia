import { playerName, type Frame } from "../../arena";
import { ArenaFrame } from "../ArenaFrames";
import css from "./BoardThumb.module.css";
import { SpillwaySvg } from "./SpillwaySvg";
import { spillwayFromFrame } from "./spillwayModel";

/**
 * One frame of any game at thumbnail size, drawn by the board components the arena uses. Spillway is its vector
 * drawing alone; a game with no vector drawing is what the arena shows for it, at half size and inert (nothing in
 * it can be clicked). It draws the frame it is given, so a sealed move stays sealed exactly as in the replay.
 */
export function BoardThumb({ frame, book }: { frame: Frame; book?: Record<string, string> }) {
  if (frame.kind === "spillway" && frame.dealt) {
    return <div className={css.thumb} data-kind="spillway" aria-hidden="true"><SpillwaySvg thumb {...spillwayFromFrame(frame, (id) => playerName(id, book, 10))} /></div>;
  }
  return (
    <div className={css.thumb} data-kind={frame.kind} aria-hidden="true">
      <div className={css.half} inert><ArenaFrame frame={frame} book={book} part="main" /></div>
    </div>
  );
}
