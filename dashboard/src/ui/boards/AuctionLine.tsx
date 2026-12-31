import { BoardTable, TableFold, type BoardPart } from "./BoardTable";
import { plural } from "./boardKit";
import kit from "./BoardKit.module.css";
import type { CSSProperties } from "react";
import motion from "./motion.module.css";
import styles from "./AuctionLine.module.css";

export interface AuctionPoint { id: string; name: string; value: number }

export interface AuctionLineProps {
  min?: number;
  max?: number;
  /** Bids revealed so far (public once revealed). A sealed bid is only a count. */
  bids: AuctionPoint[];
  sealed?: number;
  /** The public base value, once the round is read. */
  base: number | null;
  /** The game is finished and the record has revealed signals and V. Without it none of them is drawn. */
  over: boolean;
  signals: AuctionPoint[] | null;
  /** V, the pot's worth. */
  value: number | null;
  /** The relay's result: who won the pot, at what bid, and the gain (negative is the winner's curse). */
  winner: { id: string; name: string; bid: number; profit: number | null } | null;
  /** The relay named a winner's curse (the bidder lost, the rest share the win). */
  curse?: boolean;
  spread?: number;
  /** Who made the step on screen: their bid is marked. */
  latest?: string | null;
  /** In a replay frame: `main` the drawing, `foot` the rules and the table. */
  part?: BoardPart;
}

/**
 * Common-value auction: one row per value on a shared scale 0-300, so no label can cover another. Sealed bids are a
 * count, never a place on the scale. After the reveal: each signal and bid as a bar, the base value and V as lines
 * through every row, and the winner's gain or loss as the stretch of its bar between V and its bid.
 */
export function AuctionLine({ min = 0, max = 300, bids, sealed = 0, base, over, signals, value, winner, spread, latest, part = "all" }: AuctionLineProps) {
  const range = max - min;
  const span = (x: number) => ((Math.min(max, Math.max(min, x)) - min) / range) * 100;
  const at = (x: number) => `${span(x)}%`;
  const sigs = over && signals ? signals : [];
  const v = over ? value : null;
  const gain = over && winner && v !== null ? (winner.profit ?? v - winner.bid) : null;
  const gainText = gain === null ? "" : gain < 0 ? `${winner!.name} paid ${-gain} more than the pot was worth: the winner's curse`
    : gain === 0 ? `${winner!.name} broke even` : `${winner!.name} gained ${gain}`;
  // After the end a bid still sealed is one its player never opened.
  const unopened = over ? "never opened" : "sealed";
  const label = `Bids on a line from ${min} to ${max}: ${bids.map((b) => `${b.name} ${b.value}`).join(", ") || "none revealed"}`
    + `${sealed ? `; ${plural(sealed, "bid")} ${unopened}` : ""}${base !== null ? `; base value ${base}` : ""}${v !== null ? `; pot worth ${v}` : ""}`;
  const rules = `one pot worth the same to all, known to nobody · a private noisy signal each${spread ? ` (±${spread})` : ""} · one sealed bid each, the highest wins value minus bid${sealed ? ` · ${plural(sealed, "bid")} ${over ? unopened : "still sealed"}` : ""}${over ? "" : " · signals and the pot's worth appear when the game ends"}`;
  return (
    <div className={`${kit.board} ${styles.root}`}>
      {part !== "foot" ? <>
      {gainText ? <p className={`${kit.headline} ${motion.then}`}><strong>{gainText}</strong> (bid {winner!.bid}, pot {v})</p> : null}
      <div className={styles.line} role="img" aria-label={label}>
        <div className={styles.guides}>
          {base !== null ? <span className={styles.base} style={{ left: at(base) }} /> : null}
          {v !== null ? <span className={`${styles.pot} ${motion.then}`} style={{ left: at(v), "--after": 1 } as CSSProperties} /> : null}
        </div>
        {base !== null ? <div className={styles.row}><span className={styles.name}>base {base}</span></div> : null}
        {sigs.map((s) => (
          <div key={s.id} className={styles.row}>
            <span className={styles.name}>{s.name} signal {s.value}</span>
            <span className={styles.track}><span className={`${styles.sig} ${motion.grow}`} style={{ width: at(s.value) }} /></span>
          </div>
        ))}
        {v !== null ? <div className={styles.row}><span className={`${styles.name} ${styles.worth}`}>V {v}</span></div> : null}
        {bids.map((b) => {
          const won = winner?.id === b.id;
          const off = won && v !== null && gain !== null;
          const far = off ? span(Math.max(b.value, v)) : 0;
          return (
            <div key={b.id} className={`${styles.row}${won ? ` ${styles.won}` : ""}`}>
              <span className={styles.name}><span className={[won ? kit.champ : "", b.id === latest ? kit.latest : ""].join(" ")}>{won ? "★ " : ""}{b.name} bid {b.value}</span></span>
              <span className={styles.track}>
                <span className={`${styles.pin} ${motion.grow}`} style={{ width: `${off ? span(Math.min(b.value, v)) : span(b.value)}%` }} />
                {off ? (
                  <>
                    <span className={`${gain < 0 ? styles.loss : styles.gain} ${motion.then}`}
                      style={{ left: `${span(Math.min(b.value, v))}%`, width: `${Math.abs(span(b.value) - span(v))}%` }} />
                    <span className={`${styles.outcome} ${motion.then}`} style={far > 55 ? { right: `${100 - span(Math.min(b.value, v))}%` } : { left: `${far}%` }}>
                      {gain < 0 ? `${gain} (curse)` : `+${gain}`}
                    </span>
                  </>
                ) : null}
              </span>
            </div>
          );
        })}
        <div className={styles.row}>
          <span className={styles.axis}>
            {[0, 0.25, 0.5, 0.75, 1].map((f) => <span key={f} className={styles.tick} style={{ left: at(min + f * range) }}>{Math.round(min + f * range)}</span>)}
          </span>
        </div>
      </div>
      {sealed ? (
        <p className={styles.sealedRow} aria-hidden>
          {Array.from({ length: sealed }, (_, i) => <span key={i} className={`${kit.hatch} ${motion.seal}`}><span className={kit.plate}>{unopened}</span></span>)}
        </p>
      ) : null}
      </> : null}
      {part === "all" ? <p className={kit.rules}>{rules}</p> : null}
      <TableFold part={part} rules={rules}>
      <BoardTable caption="Common-value auction" head={["player", "bid", "signal"]}>
        {bids.map((b) => (
          <tr key={b.id}>
            <th scope="row">{b.name}{winner?.id === b.id ? " (won the pot)" : ""}</th><td>{b.value}</td>
            <td>{over ? (sigs.find((s) => s.id === b.id)?.value ?? "never revealed") : "private"}</td>
          </tr>
        ))}
        {sealed ? <tr><th scope="row">{unopened}</th><td>{plural(sealed, "bid")} not revealed</td><td /></tr> : null}
        {!bids.length && !sealed ? <tr><th scope="row">none</th><td>no bid yet</td><td /></tr> : null}
        <tr><th scope="row">base value</th><td>{base !== null ? base : "not known yet"}</td><td /></tr>
        <tr><th scope="row">pot worth V</th><td>{v !== null ? v : "not known yet"}</td><td /></tr>
        {gain !== null ? <tr><th scope="row">winner&apos;s result</th><td>{gain}</td><td>{gainText}</td></tr> : null}
      </BoardTable>
      </TableFold>
    </div>
  );
}
