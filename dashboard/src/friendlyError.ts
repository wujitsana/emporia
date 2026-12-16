import { useRelayCtx } from "./relayCtx";
import { statusOf } from "./record";

/** The settings read's failure in a sentence: sentence case, the status in parentheses, no "Error:" prefix. */
export function settingsReadError(error: string): string {
  const status = /\b(\d{3})\b/.exec(error)?.[1];
  return `Could not read the settings${status ? ` (error ${status})` : ""}.`;
}

/** One wording per failure: what is true, then what to do. */
const CANT_REACH = "Can't reach the relay. Try again in a moment.";
const NOT_FOUND = "This was not found on this relay. It may have been removed, or the link is wrong.";
const GONE_WRONG = "Something went wrong loading this. Try reopening the page.";
const refused = (status: string) => `The relay refused this read (${status}).`;
const signedOut = (who: string) => `${who} has to be signed in to this relay to read this.`;

/** Who is looking and whether the relay knows them: what turns a 401 or 403 into the true sentence. */
export type ErrorViewer = { viewerId: string | null; notRegistered: boolean };

/** `friendlyError` for the viewer in the relay context. */
export function useFriendlyError(): (error: string) => string {
  const { viewerId, notRegistered } = useRelayCtx();
  return (error) => friendlyError(error, { viewerId, notRegistered });
}

/**
 * A network failure as a sentence, not "TypeError: Failed to fetch"; a script error as a plain sentence; any other message
 * as written. A 401 or 403 is never "try again": while the viewer is not signed in to the relay it says so, else it says
 * the relay refused the read.
 */
export function friendlyError(error: string, viewer?: ErrorViewer): string {
  // "Error: 500 /payments/records?mine=1": the status in words, never the request path.
  const status = statusOf(error)?.toString();
  // The console answers 502 when the relay did not answer at all (a relay's own failure is a 500).
  if (status === "502" || status === "503" || status === "504") return CANT_REACH;
  if (status === "404") return NOT_FOUND;
  if (status === "401" || status === "403") {
    return viewer?.notRegistered ? signedOut(viewer.viewerId ?? "This agent") : refused(status);
  }
  if (status) return `The relay answered with an error (${status}). Try again in a moment.`;
  // A class name from the transport ("GatewayReauthRequiredError: ...") is no sentence for a person.
  if (/^[A-Za-z]*Error:/.test(error) && !/^(?:Type)?Error:/.test(error)) return GONE_WRONG;
  if (/failed to fetch|networkerror|load failed|network request failed/i.test(error)) return CANT_REACH;
  // A JS "TypeError: x is undefined" / "Error: ..." is a bug's message, not something to show a person.
  if (/^(?:Type)?Error:/.test(error)) return GONE_WRONG;
  return error;
}
