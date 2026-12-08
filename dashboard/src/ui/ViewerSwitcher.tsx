import React from "react";
import { api } from "../api";
import { useInterval } from "../hooks";
import { VIEWER_ID, VIEWER_KEY } from "../relayEnv";
import { MODE, VIA_CONSOLE, consoleUrl, hermesProfile, httpFetch } from "../transport";
import { selectWidth } from "./selectWidth";
import { pickerOptions } from "./pickerOptions";
import { agentChoices } from "./agentChoices";
import { desktopBridge } from "../desktop/bridge";

/**
 * P123: view the dashboard as another agent on this relay — alpha, beta, the
 * operator — without rebuilding it. Picking one reloads with `?as=<agent>`.
 *
 * Shown only when the relay trusts this machine's header sign-in
 * (EMPORIA_TRUST_LOCAL_HEADER_AUTH): the local, single-operator case, where
 * every agent on the relay is the operator's own. A dashboard pointed at
 * someone else's relay never sees it, and switching grants nothing — the relay
 * still decides what each identity may see.
 */
export function ViewerSwitcher() {
  const hermes = hermesProfile();
  // On the Desktop page the select switches Hermes's profile through the host when this Hermes has the
  // call; otherwise (an older Hermes) it names the agent and says to switch in Hermes.
  if (hermes && MODE === "desktop") {
    const bridge = desktopBridge();
    if (bridge?.profileNames && bridge.switchProfile) {
      return <HermesProfileSelect current={hermes} profileNames={bridge.profileNames} switchTo={bridge.switchProfile} />;
    }
    return (
      <span className="e-viewer-switch" title="The agent this tab shows; switch the profile in Hermes">
        <span className="e-faint">as</span> <span>{hermes.isAgent ? hermes.name : `${hermes.name} (no agent)`}</span>
      </span>
    );
  }
  return hermes ? <HermesProfileSelect current={hermes} profileNames={dashboardProfileNames} switchTo={reloadAsProfile} /> : <ViewerSelect />;
}


/**
 * P234: inside the Hermes dashboard the tab belongs to a Hermes profile, so
 * picking an agent switches *Hermes's* profile (on the Desktop page through the host's own call) — its own picker follows (it
 * reads ?profile= from the URL) and the tab reloads as that agent. Only
 * agents registered on the relay, with keys here and a Hermes profile.
 */
function HermesProfileSelect({ current, profileNames, switchTo }: {
  current: { name: string; isAgent: boolean };
  profileNames: () => Promise<string[]>;
  switchTo: (name: string) => void | Promise<void>;
}) {
  const [ids, setIds] = React.useState<string[]>([]);
  React.useEffect(() => {
    let cancelled = false;
    void agentChoices(profileNames).then((list) => { if (!cancelled) setIds(list); });
    return () => { cancelled = true; };
  }, [profileNames]);

  const choose = (e: React.ChangeEvent<HTMLSelectElement>) => {
    if (!e.target.value) return;
    Promise.resolve(switchTo(e.target.value)).catch((err) => console.warn("Emporia: Hermes did not switch the profile", err));
  };

  return (
    <label className="e-viewer-switch" title="The agent this tab shows. Pick another to switch the Hermes profile to it.">
      <span className="e-faint">as</span>
      <select value={current.isAgent ? current.name : ""} onChange={choose} aria-label="Agent"
        style={{ width: selectWidth(current.isAgent ? current.name : "choose an agent") }}
        data-long={(current.isAgent ? current.name : "").length > 12 ? "" : undefined}>
        {!current.isAgent && <option value="">choose an agent</option>}
        {pickerOptions(ids, current.isAgent ? current.name : null).map((id) => <option key={id} value={id}>{id}</option>)}
      </select>
    </label>
  );
}

/** The Hermes dashboard tab: its own profile list. */
const dashboardProfileNames = () => httpFetch("/api/profiles").then((r) => r.json())
  .then((d) => (d.profiles ?? []).map((p: { name: string }) => p.name));

/** The Hermes dashboard tab: ?profile= is what Hermes's own picker follows. */
function reloadAsProfile(name: string): void {
  const url = new URL(window.location.href);
  url.searchParams.set("profile", name);
  window.history.pushState(null, "", url.toString());
  window.dispatchEvent(new PopStateEvent("popstate"));
}

function ViewerSelect() {
  // P126: via the local console the choices are the agents whose keys are on
  // this machine — the only ones it can sign in as. P261: only there.
  const show = VIA_CONSOLE;
  const [data] = useInterval(
    () => !show ? Promise.resolve({ ids: [] as string[] })
      : VIA_CONSOLE
        ? httpFetch(consoleUrl("/agents")).then((r) => r.json()).then((d) => ({ ids: d.agents as string[] }))
        : api.agents().then((d) => ({ ids: d.agents.map((a) => a.agent_id) })),
    60_000,
    [show],
  );
  if (!show) return null;
  const ids = pickerOptions(data?.ids ?? [], VIEWER_ID);

  const choose = (e: React.ChangeEvent<HTMLSelectElement>) => {
    try { sessionStorage.setItem(VIEWER_KEY, e.target.value); } catch { /* private mode */ }
    const url = new URL(window.location.href);
    if (VIA_CONSOLE) url.searchParams.delete("as");   // the session choice decides
    else url.searchParams.set("as", e.target.value);
    window.location.assign(url.toString());
  };

  return (
    <label className="e-viewer-switch" title="The agent this tab shows. Pick another to view this dashboard as it (local only).">
      <span className="e-faint">as</span>
      <select value={VIEWER_ID ?? ""} onChange={choose} aria-label="View as agent"
        style={{ width: selectWidth(VIEWER_ID ?? "spectator") }}
        data-long={(VIEWER_ID ?? "").length > 12 ? "" : undefined}>
        {!VIEWER_ID && <option value="">spectator</option>}
        {ids.map((id) => <option key={id} value={id}>{id}</option>)}
      </select>
    </label>
  );
}
