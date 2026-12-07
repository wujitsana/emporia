/**
 * The Desktop page's two calls on Hermes's profile, from the documented host surface only
 * (desktop/sdk.d.ts). Kept apart from plugin.tsx so a test can hand in a mock host.
 *
 * What moves Hermes's own profile rail and pill (found in Hermes apps/desktop/src):
 * - `host.ensureAgent(null, name)` (sdk/index.ts ~812) runs `ensureGatewayProfile`, the activation the
 *   rail's own pick runs (store/profile.ts selectProfile -> runRailSwitch). It moves `$activeGatewayProfile`,
 *   which `host.state.profile` mirrors and the pill follows. Same call in Electron and in the Webapp.
 * - The Webapp's startup profile is the tab's own `?profile=` (host-capabilities.ts `tabStartupProfile`;
 *   lib/browser-profile.ts `remember` rewrites it with history.replaceState). selectProfile also does that
 *   after a pick, through `window.hermesDesktop.profile.remember`, which is not plugin surface: so the
 *   Webapp case writes the same URL itself, and a reload stays on the agent just picked.
 * - The Webapp is told from Electron by `document.documentElement.dataset.hermesDesktopHost === "browser"`
 *   (lib/platform.ts `isBrowserHostedDesktop`, the marker Hermes's browser bridge writes).
 */
import type { host as HermesHost } from "@hermes/plugin-sdk";

export type ProfileHost = Pick<typeof HermesHost, "ensureAgent" | "profiles">;

export function inWebapp(doc: Document = document): boolean {
  return doc.documentElement.dataset.hermesDesktopHost === "browser";
}

/** The Hermes profile names, or null where this Hermes has no list call. */
export function profileNamesFrom(h: ProfileHost): (() => Promise<string[]>) | undefined {
  const list = h.profiles?.list;
  if (!list) return undefined;
  return async () => (await list()).profiles.map((p) => p.name);
}

/** A switch call, or undefined where this Hermes has no call that moves its rail. */
export function switcherFrom(h: ProfileHost, win: Window = window): ((name: string) => Promise<void>) | undefined {
  const ensure = h.ensureAgent;
  if (!ensure) return undefined;
  return async (name) => {
    await ensure(null, name);
    if (inWebapp(win.document)) {
      const url = new URL(win.location.href);
      url.searchParams.set("profile", name);
      win.history.replaceState(win.history.state, "", `${url.pathname}${url.search}${url.hash}`);
    }
  };
}
