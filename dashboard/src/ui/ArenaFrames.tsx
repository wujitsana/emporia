import Text from "@kit/Text";
import Chessboard from "@kit/Chessboard";
import type { Frame, Slot } from "../arena";
import { playerName } from "../arena";
import { fenToBoard } from "../fen";
import { ResultBand } from "../replay/ResultBand";
import { ResultBanner, Verdict } from "../replay/ResultBanner";
import { FoldDetail } from "./FoldDetail";
import { SetPlayBoard } from "./boards/SetPlayBoard";
import { modelFromFrame } from "./boards/setPlayModel";
import { AuctionLine } from "./boards/AuctionLine";
import { BargainSplit } from "./boards/BargainSplit";
import { DiceTable } from "./boards/DiceTable";
import { SpillwayBoard } from "./boards/SpillwayBoard";
import { spillwayFromFrame } from "./boards/spillwayModel";
import { TesseractBoard } from "./boards/TesseractBoard";
import { TesseractPanel } from "./TesseractPanel";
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

/** The state of the match at one step, whatever the game. */
export function ArenaFrame({ frame, book, part = "all", unfold = false }: {
  frame: Frame; book: Book;
  /** Show a finished game's detail instead of folding it behind a line (the watch card has no one to open it). */
  unfold?: boolean;
  /** `main` is the drawing, `foot` what a replay frame puts under its step bar (the key, the board as a table); most games have no foot. */
  part?: "all" | "main" | "foot";
}) {
  if (part === "foot" && frame.kind !== "spillway") return null;
  if (frame.kind === "blotto" || frame.kind === "two-thirds" || frame.kind === "lowest-unique") {
    const unit = frame.kind === "blotto" ? "fields" : "pick";
    return (
      <div className="e-arena-frame" data-kind={frame.kind}>
        {frame.verdict ? <Verdict>{frame.verdict.why}</Verdict> : null}
        <FoldDetail fold={!!frame.verdict && !unfold} label="the moves, round by round">
        <Text className="e-dim">
          {frame.rounds > 1 ? `Round ${frame.round} of ${frame.rounds} · ` : ""}{frame.phase} phase
        </Text>
        <SetPlayBoard model={modelFromFrame(frame, (id) => playerName(id, book, 10))} />
        <Slots slots={frame.slots} book={book} />
        {frame.fields ? (
          <Text className="e-faint" style={{ fontSize: 12 }}>
            {unit} won: {frame.fields.map((w) => (w ? playerName(w, book, 10) : "tie")).join(" · ")}
          </Text>
        ) : null}
        {frame.past.length > 0 ? (
          <div className="e-arena-past">
            <Text className="e-dim" style={{ fontSize: 12 }}>Earlier rounds</Text>
            {frame.past.map((r) => (
              <Text key={r.round} className="e-faint" style={{ fontSize: 12, display: "block" }}>
                round {r.round}: {Object.entries(r.moves).map(([p, m]) => `${playerName(p, book, 10)} ${moveText(m)}`).join("  vs  ")}
              </Text>
            ))}
          </div>
        ) : null}
        </FoldDetail>
      </div>
    );
  }
  if (frame.kind === "dice") {
    return (
      <div className="e-arena-frame" data-kind="dice">
        <ResultBanner result={frame.result} book={book} />
        <FoldDetail fold={!!frame.result && !unfold} label="the bids and the dice">
        <DiceTable {...diceFromFrame(frame, (id) => playerName(id, book, 10))} />
        {frame.call ? <Text className="e-faint" style={{ fontSize: 12 }}>secrets revealed: {frame.revealed.length}</Text> : null}
        {!frame.dice && frame.call ? <Text className="e-faint" style={{ fontSize: 12 }}>dice stay hidden until the record reveals them</Text> : null}
        </FoldDetail>
      </div>
    );
  }
  if (frame.kind === "auction") {
    return (
      <div className="e-arena-frame" data-kind="auction">
        <ResultBanner result={frame.result} book={book} />
        <FoldDetail fold={!!frame.result && !unfold} label="the bids and the signals">
        <AuctionLine {...auctionFromFrame(frame, (id) => playerName(id, book, 10))} />
        {frame.secrets.length ? <Text className="e-faint" style={{ fontSize: 12 }}>secrets revealed: {frame.secrets.length}</Text> : null}
        {frame.value === null ? <Text className="e-faint" style={{ fontSize: 12 }}>V stays unknown until the secrets are revealed</Text> : null}
        </FoldDetail>
      </div>
    );
  }
  if (frame.kind === "bargain") {
    return (
      <div className="e-arena-frame" data-kind="bargain">
        <ResultBanner result={frame.result} book={book} />
        {frame.result && frame.ended ? <Verdict live={false}>{playerName(frame.ended.by, book)} {frame.ended.how} offer {frame.offers.length}.</Verdict> : null}
        <FoldDetail fold={!!frame.result && !unfold} label={`the offers and the hands (${frame.offers.length})`}>
        <BargainSplit {...bargainFromFrame(frame, (id) => playerName(id, book, 10))} />
        {frame.ended && !frame.result ? <Verdict live={false}>{playerName(frame.ended.by, book)} {frame.ended.how} offer {frame.offers.length}.</Verdict> : null}
        </FoldDetail>
      </div>
    );
  }
  if (frame.kind === "spillway") {
    const props = spillwayFromFrame(frame, (id) => playerName(id, book, 10));
    return (
      <div data-kind={part === "foot" ? undefined : "spillway"}>
        {props.verdict && part !== "foot" ? <ResultBand>{props.verdict}</ResultBand> : null}
        <SpillwayBoard {...props} part={part} />
      </div>
    );
  }
  if (frame.kind === "tesseract") {
    const props = tesseractFromFrame(frame, (id) => playerName(id, book, 10));
    return (
      <div className="e-arena-frame" data-kind="tesseract">
        {props.verdict ? <Verdict>{props.verdict}</Verdict> : null}
        <FoldDetail fold={!!props.verdict && !unfold} label="the rounds and the pushes">
        <TesseractPanel frame={frame} name={(id) => playerName(id, book, 10)} />
        <TesseractBoard {...props} />
        </FoldDetail>
      </div>
    );
  }
  if (frame.kind === "log") {
    return (
      <div className="e-arena-frame" data-kind="log">
        {frame.rows.length === 0 ? <Text className="e-faint">Nothing has happened yet.</Text> : frame.rows.map((r) => (
          <Text key={r.n} style={{ fontSize: 12, display: "block" }}>
            <span className="e-faint">{r.n}</span> <span className="e-dim">{playerName(r.agent, book, 12)}</span> {r.text}
          </Text>
        ))}
      </div>
    );
  }
  if (frame.kind === "chess" && frame.fen) return <Chessboard board={fenToBoard(frame.fen)} key={frame.fen} />;
  return null;
}
