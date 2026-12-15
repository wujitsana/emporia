/**
 * The standalone console's page secret (src/emporia/console/app.py, `_authorized`).
 *
 * The console's one-time link sets a cookie and redirects to `/#console=<secret>`. Cookies are not port-scoped, so
 * any other service on 127.0.0.1 may see the cookie; this second secret never leaves this page's origin. The page
 * takes it out of the address bar at once, tries it against the console, and only then keeps it in its own origin's
 * storage (per scheme, host and port: a page on another port cannot read it). A page elsewhere can open this one
 * with a fragment of its own making; the console refuses that one, so the secret in use stays. It rides every request
 * to the console as a header, and a socket as a subprotocol (a browser's socket cannot carry a header).
 *
 * Imports only ownPage.ts (the page's address; nothing behind it inside Hermes, where there is no console link):
 * main.tsx settles the secret before the app's modules load (viewerBootstrap.ts).
 */
import { OWN_PAGE, pageHash, replacePageHash } from "./ownPage";

export const CONSOLE_SECRET_HEADER = "x-emporia-console-secret";
export const CONSOLE_SECRET_PROTOCOL = "emporia.console.";

const KEY = "emporia_console_secret";
const FROM_LINK = /^#console=([A-Za-z0-9_-]{32,128})$/;
/** A route that needs the page secret and changes nothing: the console answers 200 only to its own secret. */
const PROBE = "/agents";

let held: string | null = null;

function stored(): string | null {
  if (!OWN_PAGE) return null; // inside Hermes the origin's storage is the host app's: never read there
  try {
    return window.localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

/**
 * Run once at start, before the router reads the hash: a secret in the address bar is taken out of it, and kept only
 * when the console accepts it (`GET /agents` with it answers 200). A refused or unreachable one leaves the secret in
 * use as it was.
 */
export async function adoptConsoleSecret(probe: typeof fetch = fetch): Promise<void> {
  if (typeof window === "undefined") return;
  const m = FROM_LINK.exec(pageHash());
  if (!m) return;
  replacePageHash("");
  const candidate = m[1];
  if (candidate === stored()) return;
  let ok = false;
  try {
    const r = await probe(PROBE, { credentials: "same-origin", headers: { [CONSOLE_SECRET_HEADER]: candidate } });
    ok = r.ok;
  } catch {
    ok = false;
  }
  if (!ok) return;
  held = candidate;
  if (!OWN_PAGE) return;
  try {
    window.localStorage.setItem(KEY, candidate);
  } catch {
    /* no storage: this tab only */
  }
}

/** The secret in use: the one this page adopted, else the one this origin kept, else null. */
export function consoleSecret(): string | null {
  if (held) return held;
  if (typeof window === "undefined") return null;
  held = stored();
  return held;
}

/** `init` with the secret added as a header (unchanged when there is none). */
export function withConsoleSecret(init: RequestInit = {}): RequestInit {
  const secret = consoleSecret();
  if (!secret) return init;
  const headers = new Headers(init.headers);
  headers.set(CONSOLE_SECRET_HEADER, secret);
  return { ...init, headers };
}

/** The subprotocols a socket to the console offers: the console's own, and the secret. */
export function consoleSocketProtocols(): string[] | undefined {
  const secret = consoleSecret();
  return secret ? ["emporia.v1", `${CONSOLE_SECRET_PROTOCOL}${secret}`] : undefined;
}

/** Tests only. */
export function _forgetConsoleSecret(): void {
  held = null;
}
