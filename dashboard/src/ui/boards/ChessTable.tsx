import { fenToBoard } from "../../fen";
import { BoardTable, TableFold, type BoardPart } from "./BoardTable";

const NAME: Record<string, string> = { k: "king", q: "queen", r: "rook", b: "bishop", n: "knight", p: "pawn" };
const FILES = ["a", "b", "c", "d", "e", "f", "g", "h"];

/** "the board as a table" for chess: every square in words (white and black pieces by name), rank 8 first. */
export function ChessTable({ fen, part }: { fen: string; part: BoardPart }) {
  const board = fenToBoard(fen);
  return (
    <TableFold part={part} rules="chess · capital letters on the board are white, small letters black">
      <BoardTable caption="Chess: the position, rank by rank" head={["rank", ...FILES]}>
        {board.map((row, ri) => (
          <tr key={ri}>
            <th scope="row">{8 - ri}</th>
            {row.map((p, ci) => (
              <td key={ci}>{p && NAME[p.toLowerCase()] ? `${p === p.toUpperCase() ? "white" : "black"} ${NAME[p.toLowerCase()]}` : ""}</td>
            ))}
          </tr>
        ))}
      </BoardTable>
    </TableFold>
  );
}
