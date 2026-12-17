import { useContext } from "react";
import { cardCommand } from "../cardCommand";
import { LookCtx } from "../lookCtx";
import { useProfileName } from "../profileName";
import { CopyCommand } from "./CopyCommand";

type Game = { session_id: string; status: string; sealed?: boolean; visibility?: string };

/**
 * Beside a finished game: the command that writes its result card and replay file (shown to copy, never run here),
 * drawn in the dashboard's current look (the link to its public replay page is `PublicLinks`, in the match header).
 */
export function CardCommand({ session }: { session: Game }) {
  const name = useProfileName();
  const command = cardCommand(session, name, useContext(LookCtx));
  if (!command) return null;
  return (
    <CopyCommand command={command} label="result card and replay file" />
  );
}
