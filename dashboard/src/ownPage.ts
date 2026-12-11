/**
 * The page's own address, history and title: everything the app reads from or writes to the page around it.
 *
 * On the local console and on a relay's page the page is the app's own, so a route is the page's hash (a link opens
 * a section, Back walks the sections), `?as=` picks the viewer and the title carries what waits.
 *
 * Inside Hermes (the dashboard tab, the Desktop page) the page is Hermes's: its address, history, query and title
 * are the host app's state, and a plugin reaches the host through its SDK only. There `OWN_PAGE` is false and every
 * call here reads nothing and writes nothing; the routes live in memory (dashboardRoute.ts). The two Hermes builds
 * also swap this module for ownPage.hosted.ts, so their bundles carry no code that touches the host page's address
 * at all (vite.plugin.config.ts, vite.desktop.config.ts).
 *
 * Imports nothing from the app: relayEnv.ts reads it at import.
 */

/** Whether the page around the app is the app's own: false inside Hermes (transport.ts `IN_HERMES`). */
export const OWN_PAGE: boolean = import.meta.env.VITE_EMPORIA_MODE !== "desktop"
  && !(typeof window !== "undefined" && (window as { __EMPORIA_HERMES_SDK__?: unknown }).__EMPORIA_HERMES_SDK__);

/** The page's query string (`?as=alpha&capture=1`), or "" where the page is not the app's. */
export function pageSearch(): string {
  return OWN_PAGE && typeof window !== "undefined" ? window.location.search : "";
}

/** The page's hash (`#/arena/games/<id>`). */
export function pageHash(): string {
  return OWN_PAGE ? window.location.hash : "";
}

/** Write the hash in place: no new history entry. */
export function replacePageHash(next: string): void {
  if (!OWN_PAGE || window.location.hash === next) return;
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${next}`);
}

/** Write the hash as a new history entry; false when it already was `next`. */
export function pushPageHash(next: string): boolean {
  if (!OWN_PAGE || window.location.hash === next) return false;
  window.history.pushState(null, "", `${window.location.pathname}${window.location.search}${next}`);
  return true;
}

/** Go to a hash, announced to `onPageHashChange` listeners. */
export function setPageHash(next: string): void {
  if (OWN_PAGE) window.location.hash = next;
}

/** Called when the hash changes from outside the app (a link, Back); returns the unsubscribe. */
export function onPageHashChange(fn: () => void): () => void {
  if (!OWN_PAGE) return () => undefined;
  window.addEventListener("hashchange", fn);
  return () => window.removeEventListener("hashchange", fn);
}

/** Whether the page has an earlier history entry to go back to. */
export function pageHasHistory(): boolean {
  return OWN_PAGE && window.history.length > 1;
}

export function pageBack(): void {
  if (OWN_PAGE) window.history.back();
}

/** Load the page again as another viewer: `?as=<agent>`, or with no `?as=` (the session's choice decides). */
export function reloadPageAs(viewer: string | null): void {
  if (!OWN_PAGE) return;
  const url = new URL(window.location.href);
  if (viewer === null) url.searchParams.delete("as");
  else url.searchParams.set("as", viewer);
  window.location.assign(url.toString());
}

export function setPageTitle(title: string): void {
  if (OWN_PAGE) document.title = title;
}
