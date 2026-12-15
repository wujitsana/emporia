import { cardCommand, replayLink } from "../cardCommand";
import { useRelayHealth } from "../healthCtx";
import { useProfileName } from "../profileName";
import { CopyCommand } from "./CopyCommand";

type Game = { session_id: string; status: string; sealed?: boolean; visibility?: string };

/**
 * Beside a finished game: the command that writes its result card and replay file (shown to copy, never run here),
 * and, on a relay that serves it, a link to the game's public replay page. The link is an address a person opens;
 * this page does not fetch it.
 */
export function CardCommand({ session }: { session: Game }) {
  const name = useProfileName();
  const health = useRelayHealth();
  const command = cardCommand(session, name);
  const link = replayLink(session, health);
  if (!command) return null;
  return (
    <>
      <CopyCommand command={command} label="result card and replay file" />
      {link && (
        <a href={link} target="_blank" rel="noopener noreferrer">public replay</a>
      )}
    </>
  );
}
