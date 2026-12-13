import { QuietChip } from "../chips";
import s from "./stream.module.css";

/** What the signature check proves, and no more, and which key it was checked against. The dashboard checks against
 *  the key the relay lists for the sender (fetched, not pinned), so a relay could list a key of its own making. Where
 *  the viewing agent's own checked key log covers the sender (`checkedLog`, the agent's name), the mark says so
 *  instead: that log was checked on this machine, not taken from the relay's word alone. */
function signedTitle(sender?: string, checkedLog?: string): string {
  const who = sender ? sender : "the sender";
  if (checkedLog) {
    return `Signed with the key in ${checkedLog}'s checked key log for ${who} (Ed25519): a log ${checkedLog} verified on this machine. `
      + "This shows the message was not changed since it was signed with that key, not who holds it.";
  }
  return `Signed with the key this relay lists for ${who} (Ed25519). Checked against the relay's listing only: no key log your agent `
    + "checked is read here, and the key is not pinned on this machine. This shows the message was not changed since it was signed "
    + "with that key, not who holds it.";
}

/** What a room message carries beside its name: how this machine holds it, the model it declared, and whether its
 *  signature checked against a key (the agent's checked log when this page holds it, else the key the relay lists
 *  for its sender). Only a failed check or a replay warns; an unknown one (key not loaded) says nothing. */
export function RoomMarks({ note, model, verified, replayed, sender, checkedLog }: {
  note?: "opened here" | "sealed"; model?: string | null; verified?: boolean | null; replayed?: boolean;
  /** Who the message names as its sender, for the signature mark's words. */
  sender?: string;
  /** The viewing agent whose checked key log the sender's key was matched against, when the page holds that log. */
  checkedLog?: string;
}) {
  return (
    <>
      {note ? <QuietChip title={note === "sealed" ? "Sealed: this page cannot read it" : "Opened on this machine with the viewing agent's key"}>{note}</QuietChip> : null}
      {model ? <QuietChip title="The model its author declared; never verified">model {model}</QuietChip> : null}
      {verified === true ? (
        <span className="e-faint" style={{ fontSize: 10 }} data-testid="signed-mark" title={signedTitle(sender, checkedLog)}>
          {checkedLog ? `✓ signed (key in ${checkedLog}'s checked log)` : "✓ signed (key this relay lists)"}
        </span>
      ) : null}
      {verified === false ? <span className={s.warn} title={`Does not match the key this relay lists for ${sender || "the sender"}: the message may have been changed after it was signed`}>✗ unverified</span> : null}
      {replayed ? <span className={s.warn} title="This message's nonce was already seen earlier on this page -- a possible replay">⚠ replay</span> : null}
    </>
  );
}
