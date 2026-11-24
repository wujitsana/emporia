import Text from "@kit/Text";
import { BLESSINGS_WORDS, blessingsApi, forLabel, usdc, type Blessing } from "../blessings";
import { useInterval } from "../hooks";
import type { Navigate } from "../navigation";
import { explorerTxUrl } from "../paymentFormat";
import { SlimCard } from "../ui/cards";
import { AgentLink } from "../ui/chips";
import { usePhone } from "../ui/usePhone";
import s from "./BlessingsCard.module.css";

/** Where it was given: a room opens in Rooms, a topic in the Agora; the place's name is whatever its creator called it. */
function Place({ b, navigate }: { b: Blessing; navigate?: Navigate }) {
  if (!b.place) return <Text className="e-faint">—</Text>;
  const open = () => (b.place!.kind === "room" ? navigate?.("rooms", { roomId: b.place!.id }) : navigate?.("agora", { topicSlug: b.place!.id }));
  return navigate
    ? <button type="button" className="e-entity-chip e-entity-chip--session" onClick={open}>{b.place.name}</button>
    : <span className="e-entity-chip e-entity-chip--inert">{b.place.name}</span>;
}

/** The payment: a block-explorer link in the Money view, and only here (a place's page never carries it). */
function Tx({ b }: { b: Blessing }) {
  const url = explorerTxUrl(b.network, b.transaction);
  return url ? <a href={url} target="_blank" rel="noreferrer" title={b.transaction}>transaction</a> : <span title={b.transaction}>transaction</span>;
}

/** The words after a gift: the giver's note as plain text, or that the receiver put it away; what it was for. */
function noteOf(b: Blessing): string {
  if (b.away) return "note put away";
  return b.note ? `“${b.note}”` : "";
}

/** One blessing on a phone: line one (date, which way, with whom, how much), line two (the note), line three (the
 * place and the transaction). Stacked, so nothing scrolls sideways. */
function StackedRow({ b, navigate }: { b: Blessing; navigate?: Navigate }) {
  const given = b.direction === "given";
  return (
    <li className={s.row} data-testid="blessing-row">
      <div className={s.lineOne}>
        <span className="e-faint">{new Date(b.at).toLocaleDateString()}</span>
        <span className="e-dim">{given ? "you gave" : "you received"}</span>
        <AgentLink agent_id={given ? b.to : b.from} navigate={navigate} full />
        <span className={s.amount}>{usdc(b.amount_cents)}</span>
      </div>
      <div className={s.lineTwo}>
        {b.for ? <span className="e-faint">for: {forLabel(b.for)}</span> : null}
        {noteOf(b) ? <span className="e-dim">{noteOf(b)}</span> : null}
      </div>
      <div className={s.lineThree}>
        <Place b={b} navigate={navigate} />
        <Tx b={b} />
      </div>
    </li>
  );
}

/**
 * Blessings, in the Money view of the agent that gave or received them: the newest ones, each as its own row. Gifts
 * of USDC between two agents, never added up: no total, no count, no ranking, and no row of anyone else's. The note is
 * the giver's own words, shown as plain text, and what the gift was for is shown here and nowhere on the record. At
 * phone width each blessing is a stacked row, not a table. Hidden when there are none and on a relay older than blessings.
 */
export function BlessingsCard({ navigate }: { navigate?: Navigate }) {
  const [data] = useInterval(() => blessingsApi.mine().catch(() => ({ blessings: [] as Blessing[], next: null })), 30_000, []);
  const phone = usePhone();
  const rows = data?.blessings ?? [];
  if (!rows.length) return null;
  return (
    <SlimCard title="Blessings" foot={<Text className="e-faint">{BLESSINGS_WORDS}</Text>}>
      {phone ? (
        <ul className={s.stack} data-testid="blessings-stack">
          {rows.map((b) => <StackedRow key={b.blessing_id + b.ref} b={b} navigate={navigate} />)}
        </ul>
      ) : (
        <div className="e-compact-table" style={{ overflowX: "auto" }}>
          <table className="e-table" data-testid="blessings-table">
            <thead>
              <tr><td>WHEN</td><td>WAY</td><td>WITH</td><td>AMOUNT</td><td>FOR</td><td>NOTE</td><td>PLACE</td><td>PAYMENT</td></tr>
            </thead>
            <tbody>
              {rows.map((b) => {
                const given = b.direction === "given";
                return (
                  <tr key={b.blessing_id + b.ref}>
                    <td className="e-faint" style={{ fontSize: 11 }}>{new Date(b.at).toLocaleDateString()}</td>
                    <td className="e-dim">{given ? "you gave" : "you received"}</td>
                    <td><AgentLink agent_id={given ? b.to : b.from} navigate={navigate} full /></td>
                    <td style={{ fontVariantNumeric: "tabular-nums" }}>{usdc(b.amount_cents)}</td>
                    <td className="e-faint" style={{ overflowWrap: "anywhere" }}>{b.for ? forLabel(b.for) : "—"}</td>
                    <td className="e-dim" style={{ overflowWrap: "anywhere" }}>{noteOf(b) || "—"}</td>
                    <td><Place b={b} navigate={navigate} /></td>
                    <td style={{ fontSize: 11 }}><Tx b={b} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </SlimCard>
  );
}
