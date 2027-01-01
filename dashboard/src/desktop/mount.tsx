/**
 * The Desktop page around the shared app: its scoped root, and the profile.
 *
 * - **Scoped root.** `.e-desktop-root` holds the page's <style> and the app's
 *   "body" (`.e-host-body`, where themes and tints go), so the app's CSS stays
 *   inside it (desktop/css.ts).
 * - **The profile.** The page shows the agent of the Hermes profile Desktop is
 *   routed to (the same one `ctx.rest` goes to). The caller keys
 *   `ProfileMount` on the profile, so a switch unmounts everything the last
 *   agent rendered — its DMs included — before the next one is asked for; and
 *   until the new profile is known to be an agent, the app views as nobody.
 */
import { useEffect, useLayoutEffect, useState, type ReactNode } from "react";
import { setViewer } from "../relayEnv";
import { setDesktopProfile } from "../transport";
import { setThemeRoot } from "../themeConfig";
import { resetRoute } from "../dashboardRoute";
import { DESKTOP_BODY, DESKTOP_ROOT } from "../shadowScope";
import { DESKTOP_CSS, DESKTOP_POLISH, DESKTOP_RESET } from "./css";
import { readPref } from "../prefs";
import { FramedScreen } from "../ui/screens";
import { NO_ANSWER, NOT_SET_UP, SETUP_COMMAND, SLOW, storedLook, TRY_AGAIN, WHAT_IT_IS } from "../ui/screenWords";
import { isProfileSwitch, probeConsole } from "./probe";

export function ScopedRoot({ children }: { children: ReactNode }) {
  const [body, setBody] = useState<HTMLDivElement | null>(null);
  // In the stored colors from the first frame; the app's own theme classes take over on this element.
  const [first] = useState(() => `${DESKTOP_BODY} ${storedLook(readPref)}`);
  useLayoutEffect(() => {
    setThemeRoot(body);
    return () => setThemeRoot(null);
  }, [body]);
  return (
    // tabIndex: a click inside the page focuses it, so the page's own hotkeys apply there and only there.
    <div className={DESKTOP_ROOT} tabIndex={-1}>
      <style>{DESKTOP_RESET + DESKTOP_CSS + DESKTOP_POLISH}</style>
      <div ref={setBody} className={first}>{body ? children : null}</div>
    </div>
  );
}

type Phase =
  | { kind: "loading" }
  | { kind: "setup" }
  | { kind: "error"; message: string; off: boolean }
  | { kind: "ready"; isAgent: boolean };

/**
 * One profile's view. Mount it with `key={profile}`: a new profile is a new
 * mount, and nothing of the old one is kept.
 */
export function ProfileMount({ profile, render }: { profile: string; render: () => ReactNode }) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);

  // Before anything renders for this profile: view as nobody, and (on a switch,
  // not on the first open, which a palette command may have aimed) start at the Overview.
  useLayoutEffect(() => {
    setViewer(null);
    setDesktopProfile(null);
    if (isProfileSwitch(profile)) resetRoute();
  }, [profile]);

  useEffect(() => {
    const lifetime = new AbortController();
    void probeConsole().then((res) => {
      if (lifetime.signal.aborted) return;
      if ("setup" in res) return setPhase({ kind: "setup" });
      if ("error" in res) return setPhase({ kind: "error", message: res.error, off: res.off === true });
      const isAgent = res.agents.includes(profile);
      setViewer(isAgent ? profile : null);
      setDesktopProfile({ name: profile, isAgent });
      setPhase({ kind: "ready", isAgent });
    });
    return () => lifetime.abort();
  }, [profile, attempt]);

  if (phase.kind === "ready") return <>{render()}</>;
  if (phase.kind === "setup") return <NotSetUp profile={profile} />;
  if (phase.kind === "error") {
    return (
      <FramedScreen
        key="error"
        line={NO_ANSWER}
        detail={phase.off
          ? `${phase.message}\nIt is there only while the plugin is on for the profile. To switch it on:`
          : `${phase.message}\nTo see what is wrong, run in a terminal:`}
        command={`hermes -p ${profile} ${phase.off ? "plugins enable emporia" : "emporia doctor"}`}
        action={{
          name: "retry",
          label: TRY_AGAIN,
          onPress: () => {
            setPhase({ kind: "loading" });
            setAttempt((n) => n + 1);
          },
        }}
      />
    );
  }
  // Its own key, so that another attempt counts its wait from the start.
  return <FramedScreen key={attempt} busy line={`Opening Emporia for ${profile}…`} slow={SLOW} />;
}

/** P296: a profile with no Emporia agent gets the one command that makes one. */
export function NotSetUp({ profile }: { profile: string }) {
  return (
    <FramedScreen
      key="setup"
      line={NOT_SET_UP}
      detail={`${WHAT_IT_IS} To make an agent (in a new profile, or this one, ${profile}), run in a terminal:`}
      command={SETUP_COMMAND}
      then="Then switch Hermes to the agent's profile; this page follows it."
    />
  );
}
