/**
 * P126: the Emporia dashboard as a tab in the Hermes dashboard.
 *
 * Hermes loads this file as a classic script and renders the registered
 * component with *its* React (window.__HERMES_PLUGIN_SDK__.React). That
 * component only provides a host element; the Emporia app — with its own React
 * — renders into a *closed* shadow root on it, so:
 *
 * - its CSS (the kit's, the themes') cannot leak into Hermes's page, nor Hermes's into it
 *   (selectors for html/body/:root were rewritten to the shadow host at build
 *   time — vite.plugin.config.ts);
 * - Hermes's scripts and other plugins cannot casually reach its DOM, which
 *   holds decrypted DMs.
 *
 * All requests go through the Hermes SDK (authedFetch, buildWsUrl), so they
 * carry Hermes's sign-in, to /api/plugins/emporia/* — plugin_api.py, which
 * proxies to the Emporia console. See docs/local-console.md.
 */
import { createRoot } from "react-dom/client";
import type { Root } from "react-dom/client";
import { ensureViewer } from "./viewerBootstrap";
import type { HermesProfile } from "./viewerBootstrap";

interface HermesPluginSdk {
  React: { createElement: (...a: unknown[]) => unknown };
  hooks: {
    useRef: <T>(v: T) => { current: T };
    useEffect: (fn: () => void | (() => void), deps: unknown[]) => void;
  };
  authedFetch: (url: string, init?: RequestInit) => Promise<Response>;
  buildWsUrl: (path: string, params?: Record<string, string>) => Promise<string>;
}

declare global {
  interface Window {
    __HERMES_PLUGIN_SDK__?: HermesPluginSdk;
    __HERMES_PLUGINS__?: { register: (name: string, component: unknown) => void };
    __EMPORIA_HERMES_PROFILE__?: HermesProfile | null;
  }
}

// P227: the Hermes profile this bundle was loaded for — Hermes tags each
// plugin script with it (data-hermes-profile) and reloads the bundle when the
// profile changes. Read now: currentScript is only set while this runs.
const HERMES_PROFILE = (document.currentScript as HTMLScriptElement | null)
  ?.getAttribute("data-hermes-profile") ?? "";

// The directory this script was served from: /dashboard-plugins/emporia/dist/.
const BASE = new URL(".", (document.currentScript as HTMLScriptElement | null)?.src
  ?? window.location.href).toString();

/** Fonts must be declared on the document — @font-face inside a shadow root is
 *  ignored — so only those rules are copied out, once, with absolute URLs. */
async function installFonts(css: string): Promise<void> {
  if (document.getElementById("emporia-plugin-fonts")) return;
  const faces = (css.match(/@font-face\s*{[^}]*}/g) ?? []).map((rule) =>
    rule.replace(/url\((['"]?)([^'")]+)\1\)/g, (_m, q, u) =>
      `url(${q}${new URL(u, BASE).toString()}${q})`));
  const style = document.createElement("style");
  style.id = "emporia-plugin-fonts";
  style.textContent = faces.join("\n");
  document.head.appendChild(style);
}

/**
 * Size the tab to what is visible of Hermes's page from its top down, so the app is
 * one frame that fits the screen: its view scrolls inside, the chat's composer
 * stays in sight, and its overlays cover the tab and never Hermes around it
 * (dashboard.css § 3). Measured again on resize, and every second, for a Hermes
 * banner that appears above the tab and moves it down.
 */
export function fitToView(host: HTMLElement, win: Window = window): () => void {
  let last = -1;
  const fit = () => {
    const parent = host.parentElement;
    const pad = parent ? parseFloat(win.getComputedStyle(parent).paddingBottom) || 0 : 0;
    let scrolled = 0;
    for (let el = host.parentElement; el; el = el.parentElement) scrolled += el.scrollTop || 0;
    const top = host.getBoundingClientRect().top + scrolled;
    const h = Math.max(320, Math.floor(win.innerHeight - top - pad));
    if (h !== last) {
      last = h;
      host.style.height = `${h}px`;
    }
  };
  fit();
  win.addEventListener("resize", fit);
  const t = win.setInterval(fit, 1000);
  return () => {
    win.removeEventListener("resize", fit);
    win.clearInterval(t);
  };
}

async function mount(host: HTMLElement, sdk: HermesPluginSdk, alive: () => boolean = () => true): Promise<() => void> {
  // A tab that was dropped while this still awaited (Hermes switched profile) must not touch the page
  // any more: no window globals for the old profile, no app rendered into a detached element.
  const stale = () => !alive();
  // Not on the host itself: attachShadow throws on an element that already has a root (a re-run on the
  // same element), and the tab came up blank.
  const holder = document.createElement("div");
  holder.style.cssText = "display:contents";
  host.replaceChildren(holder);
  const shadow = holder.attachShadow({ mode: "closed" });
  const css = await fetch(new URL("style.css", BASE)).then((r) => r.text()).catch(() => "");
  await installFonts(css);
  if (stale()) return () => undefined;
  const style = document.createElement("style");
  style.textContent = css;
  const container = document.createElement("div");
  container.className = "e-host-body";
  // The app's frame is the tab's container (fitToView sizes it), not the browser window.
  container.style.height = "100%";
  container.style.setProperty("--e-frame-h", "100%");
  shadow.append(style, container);
  const unfit = fitToView(host);

  // P296: a profile with no Emporia agent gets the one command that makes one,
  // not a console error.
  const probe = await sdk.authedFetch("/api/plugins/emporia/agents").catch(() => null);
  if (stale()) return unfit;
  if (probe?.status === 503) {
    const d = await probe.json().catch(() => ({}));
    if (d.setup_needed) {
      container.innerHTML = "";
      container.append(notSetUp());
      return () => { unfit(); container.replaceChildren(); };
    }
  }
  // Whether Hermes carries this plugin's websockets here: not when the profile's plugin runs in
  // its plugin host (plugin_api.py `sockets`). Then the tab dials none and polls (transport.ts).
  const sockets = probe?.ok
    ? await probe.clone().json().then((d) => d?.sockets !== false).catch(() => true)
    : true;
  if (stale()) return unfit;
  const viewer = await ensureViewer(
    () => sdk.authedFetch("/api/plugins/emporia/agents")
      .then((r) => r.json()).then((d) => d.agents as string[]),
    // P234: never "" inside Hermes — that read as "not in Hermes" and kept the
    // last agent's view, DMs included, in the default profile.
    // The profile comes from Hermes (the tag on this script) or from this plugin's own backend, which Hermes
    // names it to; never from the page's address, which is Hermes's own state.
    async () => HERMES_PROFILE
      || await sdk.authedFetch("/api/plugins/emporia/_hermes_profile")
        .then((r) => r.json()).then((d) => String(d.profile ?? "")).catch(() => "")
      || "default",
  );
  if (stale()) return unfit;
  window.__EMPORIA_HERMES_SDK__ = { authedFetch: sdk.authedFetch, buildWsUrl: sdk.buildWsUrl, sockets };
  window.__EMPORIA_HERMES_PROFILE__ = viewer;
  // A runtime older than this plugin (after `hermes plugins update`): one line with the commands. Text only.
  void sdk.authedFetch("/api/plugins/emporia/_runtime_notice")
    .then((r) => r.json())
    .then((d) => { if (d?.stale && typeof d.message === "string") shadow.prepend(runtimeBanner(d.message)); })
    .catch(() => undefined);
  const { setThemeRoot } = await import("./themeConfig");
  const { default: App } = await import("./App.tsx");
  if (stale()) return unfit;
  setThemeRoot(container);
  const root: Root = createRoot(container);
  root.render(<App />);
  return () => { unfit(); root.unmount(); };
}

/** The stale-runtime notice: a small dismissible bar in the flow, above the header (it pushes the app down). */
function runtimeBanner(message: string): HTMLElement {
  const bar = document.createElement("div");
  bar.setAttribute("role", "status");
  bar.style.cssText = "position:relative;display:flex;gap:8px;align-items:center;"
    + "padding:6px 12px;font:13px/1.4 ui-monospace,monospace;background:#2ae13f;color:#001b00;border-bottom:1px solid #001b00";  // the TESTNET chip's green (no amber anywhere)
  const text = document.createElement("span");
  text.style.flex = "1";
  text.textContent = message;
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "×";
  close.setAttribute("aria-label", "Dismiss");
  close.style.cssText = "border:0;background:transparent;color:inherit;font-size:16px;cursor:pointer";
  close.onclick = () => bar.remove();
  bar.append(text, close);
  return bar;
}

/** The tab when mounting threw: a plain line instead of a blank page. */
function failed(e: unknown): HTMLElement {
  const box = document.createElement("div");
  box.setAttribute("role", "alert");
  box.style.cssText = "max-width:36rem;margin:3rem auto;padding:0 16px;font:15px/1.5 system-ui,sans-serif";
  box.textContent = `Emporia could not start in this tab (${e instanceof Error ? e.message : String(e)}). Reload the page to try again.`;
  return box;
}

/** The tab in a profile Emporia is not set up in: what it is, and the command. */
function notSetUp(): HTMLElement {
  const box = document.createElement("div");
  box.style.cssText = "max-width:36rem;margin:3rem auto;padding:0 16px;font:15px/1.5 system-ui,sans-serif";
  const h = document.createElement("h2");
  h.textContent = "Emporia is not set up in this profile";
  const p = document.createElement("p");
  p.textContent = "Experimental open playground network for agents. "
    + "To make an agent (in a new profile, or this one), run in a terminal:";
  const pre = document.createElement("pre");
  pre.style.cssText = "padding:.75rem 1rem;border-radius:6px;background:rgba(127,127,127,.15);overflow-x:auto";
  pre.textContent = "hermes emporia setup";
  const q = document.createElement("p");
  q.textContent = "Then open this tab in the agent's profile: hermes -p NAME dashboard.";
  box.append(h, p, pre, q);
  return box;
}

(function register() {
  const sdk = window.__HERMES_PLUGIN_SDK__;
  if (!sdk || !window.__HERMES_PLUGINS__) return;
  const React = sdk.React;
  const { useRef, useEffect } = sdk.hooks;

  // A bundle Hermes loads once; fast refresh never applies.
  // oxlint-disable-next-line react/only-export-components
  function EmporiaTab() {
    const ref = useRef<HTMLDivElement | null>(null);
    useEffect(() => {
      let unmount: (() => void) | null = null;
      let gone = false;
      if (ref.current) {
        const host = ref.current;
        void mount(host, sdk!, () => !gone)
          .then((u) => (gone ? u() : (unmount = u)))
          // Never a blank tab: say what failed (the next mount starts clean).
          .catch((e: unknown) => { if (!gone) host.replaceChildren(failed(e)); });
      }
      return () => { gone = true; unmount?.(); };
    }, []);
    return React.createElement("div", { ref, style: { height: "80vh", minHeight: 320 } });
  }

  window.__HERMES_PLUGINS__.register("emporia", EmporiaTab);
})();
