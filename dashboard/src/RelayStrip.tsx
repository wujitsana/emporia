import BlockLoader from "@kit/BlockLoader";
import Text from "@kit/Text";
import type { ReactNode } from "react";
import type { RelayHealth } from "./hooks";
import { toWsUrl } from "./hooks";
import { resolveRelayUrl } from "./relayEnv";
import { relayLabel } from "./relayLabel";
import { socketsCarried } from "./transport";
import { moneyChip } from "./moneyChip";
import { RecognitionChip } from "./ui/RecognitionChip";

// P42: internal to this file — see the note on trustBadge in AgentsView.
function relayWsOrigin(httpRelay?: string): string {
  const relay = httpRelay && httpRelay.length > 0 ? httpRelay : resolveRelayUrl();
  return toWsUrl(relay).replace(/\/$/, "");
}

function relayEventsWsUrl(httpRelay?: string): string {
  return `${relayWsOrigin(httpRelay)}/ws/events`;
}

function StatusChip({
  ok,
  label,
  labelClass,
  title,
  loading,
  liveLoader,
  onOpen,
}: {
  ok: boolean;
  label: string;
  labelClass?: string;
  title: string;
  loading?: boolean;
  /** When connected/ok, show the kit's BlockLoader instead of a static dot (events stream). */
  liveLoader?: boolean;
  /** With a way to open it, the chip is a button (the relays page). */
  onOpen?: () => void;
}) {
  let indicator: ReactNode;
  if (loading) {
    indicator = (
      <span className="e-status-chip__loader" aria-hidden>
        <BlockLoader mode={0} />
      </span>
    );
  } else if (ok && liveLoader) {
    indicator = (
      <span className="e-status-chip__loader" aria-hidden>
        <BlockLoader mode={0} />
      </span>
    );
  } else {
    indicator = (
      <span className="e-status-chip__dot" aria-hidden>
        {ok ? "●" : "○"}
      </span>
    );
  }

  const body = (
    <>
      {indicator}
      <span className={`e-status-chip__label${labelClass ? ` ${labelClass}` : ""}`}>{label}</span>
    </>
  );
  const cls = `e-status-chip${ok ? " is-ok" : ""}`;
  return onOpen
    ? <button type="button" className={`${cls} e-status-chip--button`} title={title} onClick={onOpen}>{body}</button>
    : <span className={cls} title={title}>{body}</span>;
}

/** What the hover says when no socket carries live updates (the lists re-read every 5 s: hooks.ts). */
export const POLL_NOTE = "This tab updates every 5 s.";

/**
 * Relay connectivity in the header.
 * - REST / “API”: HTTP GET /health (relay up, its name, version).
 * - events: WebSocket /ws/events (live session pushes to the dashboard).
 */
export function RelayStrip({
  relayUrl,
  wsConnected,
  health,
  compact = false,
  showWs = false,
  down = false,
  onOpenRelays,
}: {
  relayUrl: string;
  wsConnected: boolean;
  health: RelayHealth | null;
  compact?: boolean;
  showWs?: boolean;
  /** The relay did not answer its last health read: the chip is hollow, not green. */
  down?: boolean;
  /** The relay chip opens the relays page (other relays, and the topics shared with them). */
  onOpenRelays?: () => void;
}) {
  const online = !down && health?.status === "ok";
  const resolved = relayUrl && relayUrl.length > 0 ? relayUrl : resolveRelayUrl();
  // The relay's own name (its public host, or "local relay"), as it says it in /health. Never the
  // address this page came from: in the Hermes tab that is the Hermes dashboard's.
  const name = relayLabel(health);
  const wsEvents = relayEventsWsUrl(resolved);

  const meta = health?.version ? `v${health.version}` : "";

  const restTitle = online
    ? "The relay is up and answering"
    : down || health
      ? "Can't reach the relay"
      : `Checking relay health…`;

  const wsTitle = wsConnected
    ? "Live updates on: new games and deals appear as they happen"
    : !socketsCarried()
      ? `Live updates off: this Hermes profile runs the plugin in its plugin host, which carries no websockets yet. ${POLL_NOTE}`
      : `Live updates off: ${POLL_NOTE}`;

  const EXPERIMENTAL_TITLE = "Experimental stage, on testnet: test money only, things may change.";
  // P6: what kind of money the amounts on screen are — test money on a testnet relay.
  const money = moneyChip(health);
  const chips = (
    <span className="e-relay-status__chips">
      {compact ? null : <RecognitionChip relayUrl={resolved} />}
      {money ? (
        <span className={`e-money-chip e-money-chip--${money.kind}`} title={money.kind === "test" ? EXPERIMENTAL_TITLE : money.title}>
          {money.label}
          {money.kind === "test" ? <span className="e-stage-word"> · experimental</span> : null}
          <span className="e-sr"> — {money.kind === "test" ? EXPERIMENTAL_TITLE : money.title}</span>
        </span>
      ) : null}
      <StatusChip
        ok={online}
        label={down ? "relay down" : name}
        labelClass="e-status-chip__label--relay"
        title={(wsConnected ? `${name}. ${restTitle}` : `${name}. ${restTitle}. ${POLL_NOTE}`) + (onOpenRelays ? " Click for other relays." : "")}
        loading={health === null && !down}
        onOpen={onOpenRelays}
      />
      <StatusChip ok={wsConnected && !down} label="live" labelClass="e-status-chip__label--live" title={wsTitle} liveLoader={wsConnected} />
    </span>
  );

  if (compact) {
    return (
      <span className="e-relay-status e-relay-status--compact">
        {chips}
      </span>
    );
  }

  return (
    <span className="e-relay-status">
      {meta ? (
        <span className="e-relay-status__meta">{meta}</span>
      ) : null}
      {chips}
      {showWs ? <Text className="e-faint">{wsEvents}</Text> : null}
    </span>
  );
}