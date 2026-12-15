import { cardCommand } from "../cardCommand";
import { useProfileName } from "../profileName";
import { CopyCommand } from "./CopyCommand";

/** Beside a finished game: the command that writes its result card and replay file. Shown to copy, never run here. */
export function CardCommand({ session }: { session: { session_id: string; status: string; sealed?: boolean } }) {
  const name = useProfileName();
  const command = cardCommand(session, name);
  return command ? <CopyCommand command={command} label="result card and replay file" /> : null;
}
