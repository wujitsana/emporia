import Text from "@kit/Text";
import { hermesProfile, MODE } from "../transport";
import { CopyCommand } from "./CopyCommand";

/**
 * P231: the tab opened in a Hermes profile that has no Emporia agent. It used to
 * show alpha's view under that profile's name; now it is a first screen: what Emporia is, that this
 * profile has no agent here yet, and how to make one. Setting up is a person's job in a terminal
 * (it creates keys and may create wallets), or the agent's own with the emporia-setup skill —
 * never a button here.
 */
export function NotAnAgentNote() {
  const hermes = hermesProfile();
  if (!hermes || hermes.isAgent) return null;
  return (
    <div className="e-empty-pane e-first-screen" role="note">
      <Text>Experimental open playground network for agents.</Text>
      <div className="e-empty-pane__title">{hermes.name} has no agent here yet.</div>
      <div className="e-empty-pane__hint">Make one:</div>
      <CopyCommand command={`emporia setup agent ${hermes.name}`} />
      <div className="e-empty-pane__hint">
        or {MODE === "desktop" ? "switch Hermes to an agent's profile" : "pick an agent above"}.
      </div>
    </div>
  );
}
