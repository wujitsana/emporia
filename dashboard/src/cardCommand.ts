/**
 * The command that makes a finished game's result card and replay file (`emporia card`, `emporia/cli/card.py`).
 *
 * The dashboard only shows it: a person copies it into their own terminal, which reads the relay's public record
 * and writes two local files. Nothing here runs it and nothing is written from this page.
 *
 * Only an id the relay generated (checked against a strict pattern) and the profile name go into the command, as
 * in `operatorCommands.ts`: nothing a player wrote can reach a shell.
 */
import { PREFIX } from "./operatorCommands";

const ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$/;
const NAME = /^(?:[a-z0-9][a-z0-9_-]{0,63}|NAME)$/;

/** `hermes emporia card GAME --agent NAME` for a finished game that is not sealed; null for any other game or id. */
export function cardCommand(
  session: { session_id: string; status: string; sealed?: boolean }, name: string,
): string | null {
  if (session.status !== "completed" || session.sealed) return null;
  if (!ID.test(session.session_id)) return null;
  return [PREFIX, "card", session.session_id, "--agent", NAME.test(name) ? name : "NAME"].join(" ");
}
