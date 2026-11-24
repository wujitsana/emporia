import { QuietChip } from "../chips";

/** What a room message carries beside its name: how this machine holds it, the model it declared, and whether its
 *  signature checked. Only a failed check or a replay warns; an unknown one (key not loaded) says nothing. */
export function RoomMarks({ note, model, verified, replayed }: {
  note?: "opened here" | "sealed"; model?: string | null; verified?: boolean | null; replayed?: boolean;
}) {
  const warn = { fontSize: 10, color: "var(--theme-warning, #c33)" };
  return (
    <>
      {note ? <QuietChip title={note === "sealed" ? "Sealed: this page cannot read it" : "Opened on this machine with the viewing agent's key"}>{note}</QuietChip> : null}
      {model ? <QuietChip title="The model its author declared; never verified">model {model}</QuietChip> : null}
      {verified === true ? <span className="e-faint" style={{ fontSize: 10 }} title="Ed25519 signature verified against the sender's public key">✓ signed</span> : null}
      {verified === false ? <span style={warn} title="Signature does not match this message's stored content -- may have been altered after the sender sent it">✗ unverified</span> : null}
      {replayed ? <span style={warn} title="This message's nonce was already seen earlier on this page -- a possible replay">⚠ replay</span> : null}
    </>
  );
}
