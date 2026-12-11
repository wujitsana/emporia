/**
 * The Desktop page's two calls on Hermes's profile, from the documented host surface only
 * (desktop/sdk.d.ts). Kept apart from plugin.tsx so a test can hand in a mock host.
 *
 * What moves Hermes's own profile rail and pill (found in Hermes apps/desktop/src):
 * - `host.ensureAgent(null, name)` (sdk/index.ts ~812) runs `ensureGatewayProfile`, the activation the
 *   rail's own pick runs (store/profile.ts selectProfile -> runRailSwitch). It moves `$activeGatewayProfile`,
 *   which `host.state.profile` mirrors and the pill follows. Same call in Electron and in the Webapp.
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
