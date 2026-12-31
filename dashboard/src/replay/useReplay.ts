import { useCallback, useEffect, useRef, useState } from "react";
import { clampStep } from "../arena";

/** Playback speeds the transport offers, and the time one step takes at 1x. */
export const SPEEDS = [1, 2, 4] as const;
export type Speed = (typeof SPEEDS)[number];
export const STEP_MS = 1200;

export interface UseReplayOptions {
  /** How many positions the replay has (a timeline's `steps.length`). */
  total: number;
  /**
   * The step the address names (`?step=N`), or null to follow the end. The route owns the address: this is read
   * on every render, clamped into the log, and `onStep` is how a new step is written back to it.
   */
  step: number | null;
  onStep: (step: number | null) => void;
  /** A live match: arriving at the last step goes back to following (null) instead of pinning it. */
  followLive?: boolean;
}

export interface Replay {
  /** The step on screen. */
  at: number;
  /** The last step. */
  last: number;
  /** False while the replay follows the end of the log. */
  pinned: boolean;
  playing: boolean;
  speed: Speed;
  setSpeed: (s: Speed) => void;
  /** Seek (and stop playing). */
  go: (n: number) => void;
  /** Play, or pause; from the end it starts over. */
  toggle: () => void;
  /** Stop and follow the end. */
  latest: () => void;
}

/**
 * The one playback path of every game's replay: the step on screen, play and pause, 1x/2x/4x, and the only
 * interval that steps a game. The step lives in the address (see `step` above), so a link opens where it names.
 */
export function useReplay({ total, step, onStep, followLive = false }: UseReplayOptions): Replay {
  const last = Math.max(0, total - 1);
  const explicit = clampStep(step, total);
  const at = explicit ?? last;
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<Speed>(1);
  const atRef = useRef(at);
  useEffect(() => { atRef.current = at; }, [at]);

  const emit = useCallback((n: number) => onStep(followLive && n >= last ? null : n), [onStep, followLive, last]);

  useEffect(() => {
    if (!playing) return;
    const t = setInterval(() => {
      if (atRef.current >= last) { setPlaying(false); return; }
      atRef.current += 1;
      emit(atRef.current);
    }, STEP_MS / speed);
    // a page nobody sees stops playing: no timer is left running behind it
    const hidden = () => { if (document.hidden) setPlaying(false); };
    if (typeof document !== "undefined") document.addEventListener("visibilitychange", hidden);
    return () => {
      clearInterval(t);
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", hidden);
    };
  }, [playing, last, speed, emit]);

  const go = useCallback((n: number) => { setPlaying(false); emit(Math.max(0, Math.min(last, n))); }, [emit, last]);
  const toggle = useCallback(() => {
    if (playing) { setPlaying(false); return; }
    if (atRef.current >= last) onStep(0);
    setPlaying(true);
  }, [playing, last, onStep]);
  const latest = useCallback(() => { setPlaying(false); onStep(null); }, [onStep]);

  return { at, last, pinned: explicit !== null, playing, speed, setSpeed, go, toggle, latest };
}
