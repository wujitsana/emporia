import { useLayoutEffect, useRef } from "react";
import { motionAllowed } from "../look";

/** One beat of a board's motion at 1x; faster playback shortens it in proportion. */
export const BEAT_MS = 300;

/**
 * The box a replayed board is drawn in. After its first drawing it lets new things move (`data-motion`, see
 * ui/boards/motion.module.css; never for a viewer who asked for less motion, or in capture mode), and with `keep`
 * it does not shrink from step to step, so what is under it stays put. `replaying` is true short of the last step:
 * a long board may then show only the round in play (`data-playing`), and the room kept is measured again.
 */
export function useStage<T extends HTMLElement = HTMLDivElement>(speed = 1, keep = true, replaying = false) {
  const ref = useRef<T>(null);
  const measured = useRef("");
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.setProperty("--beat", `${Math.round(BEAT_MS / speed)}ms`);
    el.toggleAttribute("data-playing", replaying);
    if (keep) {
      const of = `${el.offsetWidth} ${replaying}`;
      if (of !== measured.current) { measured.current = of; el.style.minHeight = ""; }
      el.style.minHeight = `${el.offsetHeight}px`;
    }
    if (!motionAllowed()) return;
    void el.offsetHeight; // what is here now has had its first style, so it does not move
    el.dataset.motion = "";
  });
  return ref;
}
