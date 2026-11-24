import kit from "./BoardKit.module.css";
import styles from "./SpillwayBoard.module.css";

/** "Drops left": one pip per drop each seat still has, beside the seat's mark (filled square, ring) and the count. */
export function SpillwayLeft({ seats, left, drops }: { seats: [string, string]; left: [number, number]; drops: number }) {
  return (
    <div className={kit.board}>
      <p className="e-arena-side__label e-dim">Drops left</p>
      <div className={styles.left} role="group" aria-label={`Drops left: ${seats[0]} ${left[0]}, ${seats[1]} ${left[1]}`}>
        {seats.map((name, i) => (
          <div key={i} style={{ display: "contents" }}>
            <span className={styles.key}><span className={i ? styles.keyB : styles.keyA} /> {name}</span>
            <span className={styles.pips} aria-hidden>
              {Array.from({ length: drops }, (_, k) => <i key={k} className={`${styles.pip}${k < left[i] ? ` ${styles.pipOn}` : ""}`} />)}
            </span>
            <b>{left[i]}</b>
          </div>
        ))}
      </div>
    </div>
  );
}
