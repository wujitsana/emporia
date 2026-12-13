/**
 * The Desktop page's two calls on Hermes's profile, from the documented host surface only
 * (desktop/sdk.d.ts). Kept apart from plugin.tsx so a test can hand in a mock host.
 *
 * What moves Hermes's own profile rail and pill (found in Hermes apps/desktop/src):
 * - `host.ensureAgent(null, name)` (sdk/index.ts ~812) runs `ensureGatewayProfile`, the activation the
 *   rail's own pick runs (store/profile.ts selectProfile -> runRailSwitch). It moves `$activeGatewayProfile`,
 *   which the pill follows. Same call in Electron and in the Webapp.
 * - `host.state.profile` is the agent this page shows. Up to Hermes 1.0.2 it is `$activeGatewayProfile`. From
 *   1.0.3 it is the agent the plugin is used for (the focused chat's owner, else the window's own agent), and it is
 *   the same derivation that routes `ctx.rest` and `ctx.socket` (store/focused-agent.ts `setPluginRequestOwner`), so
 *   the page always shows the agent its requests reach. A switch clears the focused chat (store/gateway-switch.ts),
 *   so after a pick it falls back to the switched-to agent. The gateway's own profile is `host.state.gatewayProfile`
 *   from 1.0.3; the page does not read it.
 * - That call is all a pick does here. The page asks nothing about which kind of host it is in and writes nothing
 *   of the host's: in the Webapp the tab's own `?profile=` (the profile a reload starts on) is Hermes's to keep,
 *   so a reload there opens the profile the address names until Hermes's `ensureAgent` moves it too.
 */
import type { host as HermesHost } from "@hermes/plugin-sdk";

export type ProfileHost = Pick<typeof HermesHost, "ensureAgent" | "profiles">;

/** The Hermes profile names, or null where this Hermes has no list call. */
export function profileNamesFrom(h: ProfileHost): (() => Promise<string[]>) | undefined {
  const list = h.profiles?.list;
  if (!list) return undefined;
  return async () => (await list()).profiles.map((p) => p.name);
}

/** A switch call, or undefined where this Hermes has no call that moves its rail. */
export function switcherFrom(h: ProfileHost): ((name: string) => Promise<void>) | undefined {
  const ensure = h.ensureAgent;
  if (!ensure) return undefined;
  return (name) => ensure(null, name);
}
