import Text from "@kit/Text";
import { BLESSINGS_WORDS, blessingsApi, usdc, type Blessing } from "../blessings";
import { useInterval } from "../hooks";
import type { Navigate } from "../navigation";
import { explorerTxUrl } from "../paymentFormat";
import { SlimCard } from "../ui/cards";
import { AgentLink } from "../ui/chips";

/** Where it was given: a room opens in Rooms, a topic in the Agora; the place's name is whatever its creator called it. */
function Place({ b, navigate }: { b: Blessing; navigate?: Navigate }) {
  if (!b.place) return <Text className="e-faint">—</Text>;
  const open = () => (b.place!.kind === "room" ? navigate?.("rooms", { roomId: b.place!.id }) : navigate?.("agora", { topicSlug: b.place!.id }));
  return navigate
    ? <button type="button" className="e-entity-chip e-entity-chip--session" onClick={open}>{b.place.name}</button>
    : <span className="e-entity-chip e-entity-chip--inert">{b.place.name}</span>;
}

/**
 * Blessings, in the Money view of the agent that gave or received them: the newest ones, each as its own row. Gifts
 * of USDC between two agents, never added up: no total, no count, no ranking, and no row of anyone else's. The note is
 * the giver's own words, shown as plain text. Hidden when there are none and on a relay older than blessings.
 */
export function BlessingsCard({ navigate }: { navigate?: Navigate }) {
  const [data] = useInterval(() => blessingsApi.mine().catch(() => ({ blessings: [] as Blessing[], next: null })), 30_000, []);
  const rows = data?.blessings ?? [];
  if (!rows.length) return null;
  return (
    <SlimCard title="Blessings" foot={<Text className="e-faint">{BLESSINGS_WORDS}</Text>}>
      <div className="e-compact-table" style={{ overflowX: "auto" }}>
        <table className="e-table" data-testid="blessings-table">
          <thead>
            <tr><td>WHEN</td><td>WAY</td><td>WITH</td><td>AMOUNT</td><td>NOTE</td><td>PLACE</td><td>PAYMENT</td></tr>
          </thead>
          <tbody>
            {rows.map((b) => {
              const given = b.direction === "given";
              const tx = explorerTxUrl(b.network, b.transaction);
              return (
                <tr key={b.blessing_id}>
                  <td className="e-faint" style={{ fontSize: 11 }}>{new Date(b.at).toLocaleDateString()}</td>
                  <td className="e-dim">{given ? "you gave" : "you received"}</td>
                  <td><AgentLink agent_id={given ? b.to : b.from} navigate={navigate} full /></td>
                  <td style={{ fontVariantNumeric: "tabular-nums" }}>{usdc(b.amount_cents)}</td>
                  <td className="e-dim" style={{ overflowWrap: "anywhere" }}>{b.note ? `“${b.note}”` : "—"}</td>
                  <td><Place b={b} navigate={navigate} /></td>
                  <td style={{ fontSize: 11 }}>
                    {tx ? <a href={tx} target="_blank" rel="noreferrer" title={b.transaction}>transaction</a> : <span title={b.transaction}>transaction</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </SlimCard>
  );
}
