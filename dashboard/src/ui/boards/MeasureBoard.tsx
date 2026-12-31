import type { MeasureRound, MeasureTurn, Part } from "../../measure";
import { BoardTable, TableFold, type BoardPart } from "./BoardTable";
import kit from "./BoardKit.module.css";
import styles from "./MeasureBoard.module.css";

export interface MeasureBoardProps {
  rounds: MeasureRound[];
  /** The two player ids in seat order, and the display name of each. */
  seats: string[];
  name: (id: string) => string;
  part?: BoardPart;
}

/** Where a number sits on the 1-100 line. */
const at = (x: number) => ((Math.min(100, Math.max(1, x)) - 1) / 99) * 100;
const said = <T,>(p: Part<T>, words: (v: T) => string) => (p.state === "shown" ? words(p.value) : p.state === "sealed" ? "sealed" : "not yet");
const Sealed = () => <span className={kit.hatch}><span className={kit.plate}>sealed</span></span>;

/**
 * Measure: for each round and clue giver, the clue in the largest words, a line between the scale's two ends with
 * the true number (a solid bar) and the other's guess (a ring), the gap between them, and the guesser's line of why.
 * Nothing sealed reaches it: a sealed part has no value to draw. The clues and lines of why are the players' words,
 * set as text.
 */
export function MeasureBoard({ rounds, seats, name, part = "all" }: MeasureBoardProps) {
  const gaps = rounds.flatMap((r) => r.turns.flatMap((t) => (t.gap === null ? [] : [t.gap])));
  const mark = (id: string) => (seats.indexOf(id) % 2 ? kit.markB : kit.markA);
  const turn = (r: MeasureRound, t: MeasureTurn) => {
    const guess = t.guess.state === "shown" ? t.guess.value : null;
    return (
      <div key={t.giver} className={styles.turn}>
        <p className={styles.who}><span className={mark(t.giver)}>{name(t.giver)}</span></p>
        {t.clue.state === "shown" ? <p className={styles.clue}>“{t.clue.value}”</p>
          : t.clue.state === "sealed" ? <p className={styles.clue}><Sealed /></p> : <p className={styles.none}>no clue yet</p>}
        <div className={styles.line}>
          {t.number !== null && guess ? (
            <span className={styles.gap} style={{ left: `${at(Math.min(t.number, guess.guess))}%`, width: `${Math.abs(at(t.number) - at(guess.guess))}%` }} />
          ) : null}
          {t.number !== null ? <span className={styles.number} style={{ left: `${at(t.number)}%` }} /> : null}
          {guess ? <span className={styles.guess} style={{ left: `${at(guess.guess)}%` }} /> : null}
        </div>
        <p className={styles.ends}><span>{r.scale?.[0] ?? "1"}</span><span>{r.scale?.[1] ?? "100"}</span></p>
        {t.clue.state === "shown" ? (
          <p className={styles.facts}>
            {t.number !== null ? <span><i className={styles.keyNumber} /> number <b>{t.number}</b></span> : null}
            {guess ? <span><i className={styles.keyGuess} /> {name(t.guesser)} guessed <b>{guess.guess}</b></span>
              : <span>{name(t.guesser)}'s guess {t.guess.state === "sealed" ? <Sealed /> : "not yet"}</span>}
            {t.gap !== null ? <span className={styles.off}>off by <b>{t.gap}</b></span> : null}
          </p>
        ) : null}
        {guess ? <p className={styles.why}>{guess.why}</p> : null}
      </div>
    );
  };
  return (
    <div className={kit.board}>
      {part !== "foot" ? (
        <div aria-hidden>
          {gaps.length ? <p className={kit.headline}>mean gap <b>{(gaps.reduce((n, g) => n + g, 0) / gaps.length).toFixed(1)}</b> over {gaps.length === 1 ? "1 guess" : `${gaps.length} guesses`}</p> : null}
          {rounds.map((r) => (
            <div key={r.n} className={styles.round} data-past={r.n < rounds.length || undefined}>
              <p className={styles.head}>round {r.n}{r.place ? ` · ${r.place}` : ""}</p>
              {r.turns.map((t) => turn(r, t))}
            </div>
          ))}
        </div>
      ) : null}
      <TableFold part={part}>
        <BoardTable caption="Measure: each clue and the guess of its number" head={["round", "clue by", "scale", "clue", "true number", "guessed by", "guess", "off by", "why"]}>
          {rounds.flatMap((r) => r.turns.map((t) => (
            <tr key={`${r.n}-${t.giver}`}>
              <th scope="row">{r.n}</th><td>{name(t.giver)}</td><td>{r.scale ? `${r.scale[0]} to ${r.scale[1]}` : "not shown"}</td>
              <td>{said(t.clue, (c) => c)}</td><td>{t.number ?? "not shown"}</td><td>{name(t.guesser)}</td>
              <td>{said(t.guess, (g) => String(g.guess))}</td><td>{t.gap ?? "not shown"}</td><td>{said(t.guess, (g) => g.why)}</td>
            </tr>
          )))}
        </BoardTable>
      </TableFold>
    </div>
  );
}
