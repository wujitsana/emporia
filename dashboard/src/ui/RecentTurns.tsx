/**
 * Home: "Recent turns", the agent's local turn journal (what started its latest relay-started and rounds turns and how
 * many tools each called). Drawn only when the local console has entries; it displays and writes nothing.
 */
import { useEffect, useState } from "react";
import s from "../home.module.css";
import { fetchTurns, turnLine, type JournalTurn } from "../turnJournal";
import { HomeBlock } from "./HomeBlock";

export function RecentTurns({ agentId, max = 5 }: { agentId: string; max?: number }) {
  const [turns, setTurns] = useState<JournalTurn[]>([]);
  useEffect(() => {
    let live = true;
    fetchTurns(agentId).then((t) => { if (live) setTurns(t); }).catch(() => undefined);
    return () => { live = false; };
  }, [agentId]);
  if (!turns.length) return null;
  return (
    <HomeBlock title="Recent turns" note="Kept on this machine: ids and counts only, never message text." quiet="">
      <ul className={s.turns}>
        {turns.slice(0, max).map((t) => <li key={`${t.at}-${t.origin}-${t.sender}`}>{turnLine(t)}</li>)}
      </ul>
    </HomeBlock>
  );
}
