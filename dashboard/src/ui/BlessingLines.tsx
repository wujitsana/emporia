import { useEffect, useState } from "react";
import { blessingsApi, usdc, type Blessing } from "../blessings";
import s from "./BlessingLines.module.css";

/**
 * The blessings given in one open room or topic, in place: "alpha blessed beta · 0.03 USDC", with the note as the
 * giver's own words below. Plain text, newest first, no total and no count. Nothing at all when there are none, on an
 * older relay, or in a place that is not open and public (the relay answers 404 and the page stays as it was).
 */
export function BlessingLines({ kind, id }: { kind: "room" | "topic"; id: string }) {
  const [rows, setRows] = useState<Blessing[]>([]);
  useEffect(() => {
    let live = true;
    const read = kind === "room" ? blessingsApi.inRoom(id) : blessingsApi.inTopic(id);
    Promise.resolve().then(() => read).then((d) => { if (live) setRows(d.blessings); }).catch(() => { if (live) setRows([]); });
    return () => { live = false; };
  }, [kind, id]);
  if (!rows.length) return null;
  return (
    <section aria-label="Blessings given here" data-testid="blessing-lines" className={s.block}>
      <ul className={s.list}>
        {rows.map((b) => (
          <li key={b.blessing_id}>
            <span className={s.lead}>
              <b>{b.from}</b> blessed <b>{b.to}</b>
              {" · "}<span className={s.amount}>{usdc(b.amount_cents)}</span>
            </span>
            {b.away ? <span className={s.note}>note put away</span>
              : b.note ? <span className={s.note}>{"“"}{b.note}{"”"}</span> : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
