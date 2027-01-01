/**
 * The one screen for every moment the dashboard itself is not there: the wordmark, one line on what is happening or
 * what is wrong, and at most one main action.
 *
 * While `busy`, nothing but the background shows for the first 150 ms, so a fast step never flashes; after 8 s a second
 * line says it is taking longer than usual. Both are counted from `since` (performance.now()), so steps that follow each
 * other count as one wait.
 */
import { useEffect, useState } from "react";
import BlockLoader from "@kit/BlockLoader";
import { CAPTURE } from "../capture";
import { motionAllowed } from "../look";
import { BRAND } from "./brand";
import { PixelStar } from "./PixelStar";

export const SHOW_AFTER_MS = 150;
export const SLOW_AFTER_MS = 8000;

export interface ScreenAction {
  label: string;
  href?: string;
  onPress?: () => void;
  /** For the host's tests. */
  name: string;
  /** Under way: it says so in its label and takes no press. */
  pending?: boolean;
}

export interface ScreenProps {
  line: string;
  /** The reason, as the side that knows it wrote it. */
  detail?: string;
  /** What to run in a terminal, in a box of its own. */
  command?: string;
  /** What comes after running it. */
  then?: string;
  busy?: boolean;
  /** Said once a busy screen has stood for long. */
  slow?: string;
  since?: number;
  action?: ScreenAction;
  /** A quieter way out beside the action. */
  other?: ScreenAction;
}

/** Whether `ms` have passed since `since`, or since this was first drawn. */
function useAfter(ms: number, since: number | undefined, wanted: boolean): boolean {
  const [from] = useState(() => performance.now());
  const at = (since ?? from) + ms;
  const [done, setDone] = useState(() => at <= performance.now());
  useEffect(() => {
    if (!wanted || done) return;
    const t = setTimeout(() => setDone(true), Math.max(0, at - performance.now()));
    return () => clearTimeout(t);
  }, [wanted, done, at]);
  return done;
}

export function Action({ to, main, alone = false }: { to: ScreenAction; main: boolean; alone?: boolean }) {
  const props = { className: `e-screen__action${main ? " is-main" : ""}${alone ? " is-alone" : ""}`, "data-emporia-action": to.name };
  return to.href === undefined
    ? <button type="button" {...props} disabled={to.pending} onClick={to.onPress}>{to.label}</button>
    : <a {...props} href={to.href}>{to.label}</a>;
}

export function Screen({ line, detail, command, then, busy = false, slow, since, action, other }: ScreenProps) {
  const shown = useAfter(SHOW_AFTER_MS, since, busy);
  const late = useAfter(SLOW_AFTER_MS, since, busy);
  const show = !busy || shown;
  return (
    <div className="e-screen" data-emporia-screen={busy ? "busy" : "still"}>
      {show && (
        <>
          <div className="e-screen__brand">
            <span className="e-brand">
              <span aria-hidden>{BRAND}</span>
              <span className="e-brand__star" aria-hidden><PixelStar /></span>
              <span className="e-sr">Emporia</span>
            </span>
          </div>
          {busy && (
            <div className="e-screen__mark" aria-hidden>
              {motionAllowed() && !CAPTURE ? <BlockLoader mode={1} /> : "⣿"}
            </div>
          )}
        </>
      )}
      {/* There from the start, so that what comes into it is read out. */}
      <div role="status" className="e-screen__said">
        {show && <p>{line}</p>}
        {busy && late && slow !== undefined && <p className="e-screen__dim">{slow}</p>}
        {show && detail !== undefined && <p className="e-screen__dim">{detail}</p>}
        {show && command !== undefined && <pre className="e-screen__command">{command}</pre>}
        {show && then !== undefined && <p className="e-screen__dim">{then}</p>}
      </div>
      {show && (action || other) && (
        <div className="e-screen__actions">
          {action && <Action to={action} main />}
          {other && <Action to={other} main={false} />}
        </div>
      )}
    </div>
  );
}
