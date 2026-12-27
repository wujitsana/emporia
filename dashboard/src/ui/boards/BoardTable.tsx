import { createContext, useContext, type ReactNode } from "react";
import styles from "./BoardKit.module.css";

/** Set by `TableFold` in the replay frame: every `BoardTable` inside is drawn for everyone, not only read aloud. */
const ShownInFold = createContext(false);

/** Which part of a board a replay frame wants: `main` the drawing, `foot` the rules and the table behind one line. */
export type BoardPart = "all" | "main" | "foot";

/**
 * A board's text alternative: a real table, visually hidden, that states every number the drawing
 * shows. Pass the header cells and the body rows.
 */
export function BoardTable({ caption, head, children, shown = false }: { caption: string; head: string[]; children: ReactNode; /** Drawn for everyone (inside a fold), not only read aloud. */ shown?: boolean }) {
  const drawn = useContext(ShownInFold) || shown;
  const table = (
    <table className={drawn ? styles.tbl : undefined}>
      <caption>{caption}</caption>
      <thead>
        <tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr>
      </thead>
      <tbody>{children}</tbody>
    </table>
  );
  // The box is hidden, not the table: a table grows past `width: 1px` and widened the page on a phone.
  // Drawn, it scrolls inside its own box.
  return <div className={drawn ? styles.scroll : styles.sr}>{table}</div>;
}

/**
 * "The board as a table" for the replay frame: with `part="foot"` the rules and the tables sit behind one line (44 px
 * to hit); with `all` the tables stay visually hidden as before; with `main` nothing is drawn (the frame's step bar
 * goes between the drawing and this).
 */
export function TableFold({ part, rules, children }: { part: BoardPart; rules?: ReactNode; children: ReactNode }) {
  if (part === "main") return null;
  if (part === "all") return <>{children}</>;
  return (
    <details className={styles.fold}>
      <summary className={styles.foldSummary}>the board as a table</summary>
      {rules ? <p className={styles.rules}>{rules}</p> : null}
      <ShownInFold.Provider value>{children}</ShownInFold.Provider>
    </details>
  );
}
