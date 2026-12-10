/**
 * The standalone console's page secret (src/emporia/console/app.py, `_authorized`).
 *
 * The console's one-time link sets a cookie and redirects to `/#console=<secret>`. Cookies are not port-scoped, so
 * any other service on 127.0.0.1 may see the cookie; this second secret never leaves this page's origin. The page
 * moves it from the address bar to its own origin's storage at once (storage is per scheme, host and port, so a page
 * on another port cannot read it) and sends it with every request to the console: as a header, and on a socket as
 * a subprotocol (a browser's socket cannot carry a header).
 *
 * Imports nothing: main.tsx asks for the agent list before the app's modules load (viewerBootstrap.ts).
 */
export const CONSOLE_SECRET_HEADER = "x-emporia-console-secret";
export const CONSOLE_SECRET_PROTOCOL = "emporia.console.";

const KEY = "emporia_console_secret";
const FROM_LINK = /^#console=([A-Za-z0-9_-]{32,128})$/;

let held: string | null = null;

/** The secret from the link's redirect (taken out of the address bar), else the one this origin kept, else null. */
export function consoleSecret(): string | null {
  if (held) return held;
  if (typeof window === "undefined") return null;
  const m = FROM_LINK.exec(window.location.hash);
  if (m) {
    held = m[1];
    try {
      window.localStorage.setItem(KEY, held);
    } catch {
      /* no storage: this tab only */
    }
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
    return held;
  }
  try {
    held = window.localStorage.getItem(KEY);
  } catch {
    held = null;
  }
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
