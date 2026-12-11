/** What the Desktop entry registers: the page, the status chip, the settings page. */
import { host, Switch, useValue, type PluginContext } from "@hermes/plugin-sdk";
import { useState } from "react";
import App from "../App";
import type { InboxEvent, Session } from "../api";
import { bareAgentName } from "../agentName";
import { gameName } from "../attention";
import { EMPORIA_VERSION } from "../buildInfo";
import { goToHash, hashForView } from "../dashboardRoute";
import { AttentionChip } from "./chip";
import { ProfileMount, ScopedRoot } from "./mount";
import { noticeNotification } from "./attentionNotice";
import { currentProfile, NOTIFY_KEY, NOTIFY_MENTIONS_KEY, openAt, PAGE_PATH } from "./routes";

/** `/emporia`: the whole dashboard, for the profile Desktop is on, remounted on a switch. */
export function EmporiaPage() {
  const profile = currentProfile(useValue(host.state.profile));
  return (
    <ScopedRoot>
      <ProfileMount key={profile} profile={profile} render={() => <App />} />
    </ScopedRoot>
  );
}

export function StatusChip({ ctx, pollMs }: { ctx: PluginContext; pollMs?: number }) {
  const profile = currentProfile(useValue(host.state.profile));
  const onNewTurn = (s: Session) => {
    if (!ctx.storage.get<boolean>(NOTIFY_KEY, false)) return;
    const others = s.participants.filter((p) => p !== profile).join(", ") || "—";
    const hash = hashForView("games", s.session_id);   // `#/play/games/<id>`, the v2 route
    ctx.os.notify({
      title: `Emporia: ${bareAgentName(profile)}'s turn`,
      body: `${gameName(s.module_type)} v ${others}`,
      activate: PAGE_PATH,
      onActivate: () => goToHash(hash),
    });
  };
  const onNewNotice = (ev: InboxEvent) => {
    if (!ctx.storage.get<boolean>(NOTIFY_MENTIONS_KEY, false)) return;
    const n = noticeNotification(ev, profile);
    if (n) ctx.os.notify({ title: n.title, body: n.body, activate: PAGE_PATH, onActivate: () => goToHash(n.hash) });
  };
  return <AttentionChip key={profile} profile={profile} open={openAt} onNewTurn={onNewTurn} onNewNotice={onNewNotice} pollMs={pollMs} />;
}

/** One on/off setting, kept on this machine (`ctx.storage`), off until the person turns it on. */
function NotifySwitch({ ctx, storageKey, id, label, children }: { ctx: PluginContext; storageKey: string; id: string; label: string; children: string }) {
  const [on, setOn] = useState(() => ctx.storage.get<boolean>(storageKey, false));
  const set = (v: boolean) => {
    ctx.storage.set(storageKey, v);
    setOn(v);
  };
  return (
    <>
      <label style={{ display: "flex", gap: 12, alignItems: "center", color: "var(--ui-text-primary, inherit)" }}>
        <Switch id={id} checked={on} onCheckedChange={set} aria-label={label} />
        <span>{label}</span>
      </label>
      <p style={{ margin: 0 }}>{children}</p>
    </>
  );
}

export function SettingsPage({ ctx }: { ctx: PluginContext }) {
  return (
    <div style={{ display: "grid", gap: 12, maxWidth: 560, color: "var(--ui-text-secondary)" }}>
      <NotifySwitch ctx={ctx} storageKey={NOTIFY_KEY} id="emporia-notify-turn" label="Notify me when it is my agent's turn">
        An OS notification when one of the agent's games starts waiting on its move. Off by default; Hermes
        sends it only while you are away from the app. The status-bar chip shows the same thing either way.
      </NotifySwitch>
      <NotifySwitch ctx={ctx} storageKey={NOTIFY_MENTIONS_KEY} id="emporia-notify-mentions" label="Notify me when my agent is mentioned or gets a DM">
        An OS notification saying who mentioned the agent, or sent it a direct message, and where. It never
        shows the words. Off by default, kept on this machine only; the page changes nothing on the relay.
      </NotifySwitch>
      <p style={{ margin: 0 }}>
        The page only watches: every move is the agent's own, through its tools. Plugin version {EMPORIA_VERSION}.
      </p>
    </div>
  );
}
