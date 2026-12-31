import Text from "@kit/Text";
import type { ReactNode } from "react";
import type { Frame, Slot } from "../arena";
import { playerName } from "../arena";
import { ResultBand } from "../replay/ResultBand";
import { Verdict } from "../replay/ResultBanner";
import { endText } from "../replay/endText";
import stage from "../replay/boardStage.module.css";
import { SetPlayBoard } from "./boards/SetPlayBoard";
import { modelFromFrame } from "./boards/setPlayModel";
import { AuctionLine } from "./boards/AuctionLine";
import { BargainSplit } from "./boards/BargainSplit";
import { DiceTable } from "./boards/DiceTable";
import type { BoardPart } from "./boards/BoardTable";
import { measureBand } from "../measure";
import { MeasureBoard } from "./boards/MeasureBoard";
import { SpillwayBoard } from "./boards/SpillwayBoard";
import { spillwayFromFrame } from "./boards/spillwayModel";
import { TesseractBoard } from "./boards/TesseractBoard";
import { TesseractPanel, TesseractReading } from "./TesseractPanel";
import { tesseractFromFrame } from "./boards/tesseractModel";
import { auctionFromFrame, bargainFromFrame, diceFromFrame } from "./boards/chanceModel";

type Book = Record<string, string> | undefined;

function moveText(m: number | number[] | undefined): string {
  if (m === undefined) return "";
  return Array.isArray(m) ? m.join(" · ") : String(m);
}

/** One seat of a commit-and-reveal table: waiting, sealed (never the move), or revealed. */
function SlotCell({ s }: { s: Slot }) {
  if (s.state === "revealed") return <span className="e-arena-move">{moveText(s.move)}</span>;
  if (s.state === "sealed") return <span className="e-arena-sealed" title="committed; hidden until its reveal step">▒▒ sealed</span>;
  return <span className="e-faint">waiting</span>;
}

function Slots({ slots, book }: { slots: Slot[]; book: Book }) {
  return (
    <ul className="e-arena-slots">
      {slots.map((s) => (
        <li key={s.agent} className={`e-arena-slot is-${s.state}`}>
          <span className="e-arena-slot__who">{playerName(s.agent, book)}</span>
          <SlotCell s={s} />
          {s.call ? <span className="e-faint e-arena-slot__call">{s.call}</span> : null}
        </li>
      ))}
    </ul>
  );
}

const small = { fontSize: 12 } as const;

/** What one game puts in the frame: the result band (the end only), the drawing, and what goes under the step bar. */
interface Parts { band: string | null; main: ReactNode; foot: ReactNode }

/** The drawing and the table behind one line, for a board that takes a `part`: all in one, or split for a frame. */
const split = (part: BoardPart, draw: (p: BoardPart) => ReactNode): Pick<Parts, "main"> & { table: ReactNode } => ({
  main: draw(part === "all" ? "all" : "main"),
  table: part === "all" ? null : draw("foot"),
});

function partsOf(frame: Frame, book: Book, part: BoardPart, latest?: string | null): Parts {
  const name = (id: string) => playerName(id, book, 10);
  if (frame.kind === "blotto" || frame.kind === "two-thirds") {
    const unit = frame.kind === "blotto" ? "fields" : "pick";
    const model = modelFromFrame(frame, name);
    const { main, table } = split(part, (p) => <SetPlayBoard model={model} latest={latest} part={p} />);
    return {
      band: frame.verdict ? frame.verdict.why : null, main,
      foot: (
        <>
          <Text className="e-dim">
            {frame.rounds > 1 ? `Round ${frame.round} of ${frame.rounds} · ` : ""}{frame.phase} phase
          </Text>
          <Slots slots={frame.slots} book={book} />
          {frame.fields ? (
            <Text className="e-faint" style={small}>
              {unit} won: {frame.fields.map((w) => (w ? name(w) : "tie")).join(" · ")}
            </Text>
          ) : null}
          {frame.past.length > 0 ? (
            <div className="e-arena-past">
              <Text className="e-dim" style={small}>Earlier rounds</Text>
              {frame.past.map((r) => (
                <Text key={r.round} className="e-faint" style={{ ...small, display: "block" }}>
                  round {r.round}: {Object.entries(r.moves).map(([p, m]) => `${name(p)} ${moveText(m)}`).join("  vs  ")}
                </Text>
              ))}
            </div>
          ) : null}
          {table}
        </>
      ),
    };
  }
  if (frame.kind === "dice") {
    const props = diceFromFrame(frame, name);
    const { main, table } = split(part, (p) => <DiceTable {...props} part={p} />);
    return {
      band: frame.result ? endText(frame.result, book) : null, main,
      foot: (
        <>
          {frame.call ? <Text className="e-faint" style={small}>secrets revealed: {frame.revealed.length}</Text> : null}
          {!frame.dice && frame.call ? <Text className="e-faint" style={small}>dice stay hidden until the record reveals them</Text> : null}
          {table}
        </>
      ),
    };
  }
  if (frame.kind === "auction") {
    const props = auctionFromFrame(frame, name);
    const { main, table } = split(part, (p) => <AuctionLine {...props} latest={latest} part={p} />);
    return {
      band: frame.result ? endText(frame.result, book) : null, main,
      foot: (
        <>
          {frame.secrets.length ? <Text className="e-faint" style={small}>secrets revealed: {frame.secrets.length}</Text> : null}
          {frame.value === null ? <Text className="e-faint" style={small}>V stays unknown until the secrets are revealed</Text> : null}
          {table}
        </>
      ),
    };
  }
  if (frame.kind === "bargain") {
    const props = bargainFromFrame(frame, name);
    const { main, table } = split(part, (p) => <BargainSplit {...props} part={p} />);
    return {
      band: frame.result ? endText(frame.result, book) : null, main,
      foot: (
        <>
          {frame.ended ? <Verdict live={false}>{playerName(frame.ended.by, book)} {frame.ended.how} offer {frame.offers.length}.</Verdict> : null}
          {table}
        </>
      ),
    };
  }
  if (frame.kind === "tesseract") {
    const props = tesseractFromFrame(frame, name);
    const { table } = split(part, (p) => <TesseractBoard {...props} part={p} />);
    return {
      band: props.verdict,
      main: (
        <>
          <TesseractPanel frame={frame} name={name} framed={part !== "all"} />
          {part === "all" ? <TesseractBoard {...props} part="all" /> : null}
        </>
      ),
      foot: <>{part === "all" ? null : <TesseractReading framed />}{table}</>,
    };
  }
  if (frame.kind === "measure") {
    const seats = frame.rounds[0].turns.map((t) => t.giver);
    const { main, table } = split(part, (p) => <MeasureBoard rounds={frame.rounds} seats={seats} name={name} latest={latest} part={p} />);
    return { band: measureBand(frame), main, foot: table };
  }
  if (frame.kind === "log") {
    return {
      band: null, foot: null,
      main: frame.rows.length === 0 ? <Text className="e-faint">Nothing has happened yet.</Text> : (
        <div className={stage.log}>
          {frame.rows.map((r) => (
            <p key={r.n}>
              <span>{r.n}</span> <span>{playerName(r.agent, book, 12)}</span>{" "}
              <span className={r.type === "commit" ? stage.sealed : undefined}>{r.text}</span>
            </p>
          ))}
        </div>
      ),
    };
  }
  return { band: null, main: null, foot: null };
}

/**
 * The state of the match at one step, whatever the game: the result band (at the end), the board, and what sits under
 * the step bar.
 */
export function ArenaFrame({ frame, book, latest, part = "all" }: {
  frame: Frame; book: Book;
  /** Who made the step on screen (a step's `agent`), so the board can mark it. */
  latest?: string | null;
  /** `main` is the band and the drawing, `foot` what a replay frame puts under its step bar (the key, the board as a table). */
  part?: "all" | "main" | "foot";
}) {
  if (frame.kind === "spillway") {
    const props = spillwayFromFrame(frame, (id) => playerName(id, book, 10));
    return (
      <div data-kind={part === "foot" ? undefined : "spillway"}>
        {props.verdict && part !== "foot" ? <ResultBand>{props.verdict}</ResultBand> : null}
        <SpillwayBoard {...props} part={part} />
      </div>
    );
  }
  const p = partsOf(frame, book, part, latest);
  return (
    <>
      {part !== "foot" && p.band ? <ResultBand>{p.band}</ResultBand> : null}
      {part !== "foot" && p.main ? <div className={stage.hero} data-kind={frame.kind}>{p.main}</div> : null}
      {part !== "main" && p.foot ? <div className={stage.foot} data-kind={part === "all" ? undefined : frame.kind}>{p.foot}</div> : null}
    </>
  );
}
