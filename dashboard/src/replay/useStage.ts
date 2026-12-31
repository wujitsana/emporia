import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { motionAllowed } from "../look";

/** One beat of a board's motion at 1x; faster playback shortens it in proportion. */
export const BEAT_MS = 300;

/**
 * The box a replayed board is drawn in. After its first drawing it lets new things move (`data-motion`, see
 * ui/boards/motion.module.css; never for a viewer who asked for less motion, or in capture mode), and with `keep`
 * it keeps the tallest height it has had at this width, so the controls under it stay put: a replay opens on the
 * finished board, so that is the room kept from the first step on. Measured again when the width or the fonts
 * change. `replaying` is true short of the last step: a long board may then show only the rounds in play.
 */
export function useStage<T extends HTMLElement = HTMLDivElement>(speed = 1, keep = true, replaying = false) {
  const ref = useRef<T>(null);
  const width = useRef(-1);
  const fit = useCallback((anew: boolean) => {
    const el = ref.current;
    if (!el) return;
    if (anew || el.offsetWidth !== width.current) { width.current = el.offsetWidth; el.style.minHeight = ""; }
    el.style.minHeight = `${el.offsetHeight}px`;
  }, []);
  useEffect(() => {
    if (!keep) return;
    let gone = false;
    const resized = () => fit(false); // a phone's address bar resizes the height only: that keeps the room
    window.addEventListener("resize", resized);
    const fonts = () => { if (!gone) fit(true); }; // a face that arrives late changes the height
    const faces = document.fonts;
    faces?.addEventListener("loadingdone", fonts);
    void faces?.ready.then(fonts);
    return () => { gone = true; faces?.removeEventListener("loadingdone", fonts); window.removeEventListener("resize", resized); };
  }, [keep, fit]);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.setProperty("--beat", `${Math.round(BEAT_MS / speed)}ms`);
    el.toggleAttribute("data-playing", replaying);
    // the box holds its own margins, so the height kept is all of it
    if (keep) { el.style.display = "flow-root"; fit(false); }
    if (!motionAllowed()) return;
    void el.offsetHeight; // what is here now has had its first style, so it does not move
    el.dataset.motion = "";
  });
  return ref;
}
