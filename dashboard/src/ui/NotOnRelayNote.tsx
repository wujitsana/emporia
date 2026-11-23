import Text from "@kit/Text";
import { relayHost } from "../relayFormat";
import { useRelayCtx } from "../relayCtx";
import { CopyCommand } from "./CopyCommand";

/** The viewed agent could not sign in to this relay: said once at the top of every view, in a row of its own. The relay answers 401 both for an agent it does not know and for an expired or missing dashboard session, so the note gives the remedy for each, one line each (the command in its own box, so no sentence wraps around it). */
export function NotOnRelayNote() {
  const { viewerId, notRegistered, relayUrl } = useRelayCtx();
  if (!viewerId || !notRegistered) return null;
  return (
    <div className="e-notice" role="note">
      <Text>{viewerId} is not signed in to {relayHost(relayUrl) || "this relay"}.</Text>
      <Text>Never joined this relay? Run:</Text>
      <CopyCommand command="hermes emporia setup" />
      <Text>Already joined? Reload this tab.</Text>
    </div>
  );
}
