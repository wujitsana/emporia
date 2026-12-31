import { useId } from "react";
import type { SpillwayBoardProps } from "./SpillwayBoard";
import v from "./SpillwaySvg.module.css";

const C = 100; // a cell
const L = 40; // room for the row numbers
const T = 70; // room for the channel numbers and the shut marker

/**
 * The Spillway board as one vector drawing, scaled to its box. Seat A is a filled square, seat B a ring, silt is hatched,
 * and the shut channel carries the words "N shut"; shape and words tell things apart, never color alone. The last drop
 * is ringed (and pulses under motion), each stone carries its move number in the cell corner, and at the end the
 * winning four are outlined and a line is drawn through them. Hidden from a screen reader: the tables state it all.
 */
export function SpillwaySvg({ thumb, ...p }: SpillwayBoardProps & { thumb?: boolean }) {
  const hatch = `hatch${useId().replace(/:/g, "")}`;
  const W = L + p.cols * C + 6;
  const H = T + p.rows * C + 6;
  const X = (c: number) => L + (c - 1) * C;
  const Y = (r: number) => T + (p.rows - r) * C;
  const gate = p.gate?.channel ?? null;
  const inLine = (c: number, r: number) => !!p.line?.some(([a, b]) => a === c && b === r);
  const channels = Array.from({ length: p.cols }, (_, i) => i + 1);
  const rows = Array.from({ length: p.rows }, (_, i) => p.rows - i);
  const cells = channels.flatMap((c) => rows.map((r) => ({ c, r, m: p.board[p.rows - r]?.[c - 1] ?? ".", n: p.moves.find((x) => x.channel === c && x.row === r)?.n })));
  const pts = p.line ? [p.line[0], p.line[p.line.length - 1]].map(([c, r]) => `${X(c) + C / 2},${Y(r) + C / 2}`) : null;
  return (
    <svg className={thumb ? v.svg : `${v.svg} ${v.read}`} viewBox={`0 0 ${W} ${H}`} aria-hidden="true" focusable="false" data-testid="spillway-svg">
      <defs>
        <pattern id={hatch} width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line className={v.silt} x1="0" y1="0" x2="0" y2="12" /></pattern>
      </defs>
      <rect className={v.ground} x={L} y={T} width={p.cols * C} height={p.rows * C} />
      {gate !== null ? <rect key={`shut-${gate}`} className={v.gateWash} x={X(gate)} y={T} width={C} height={p.rows * C} fill={`url(#${hatch})`} /> : null}
      {channels.map((c) => c === gate ? (
        <g key={c} data-testid="shut-marker">
          <rect className={v.gate} x={X(c) + 4} y={12} width={C - 8} height={46} />
          <text className={v.gateWord} x={X(c) + C / 2} y={42}>{c} shut</text>
        </g>
      ) : <text key={c} className={v.colNo} x={X(c) + C / 2} y={46}>{c}</text>)}
      {rows.map((r) => <text key={r} className={v.rowNo} x={L - 12} y={Y(r) + C / 2 + 6}>{r}</text>)}
      {cells.map(({ c, r, m, n }) => {
        const x = X(c), y = Y(r);
        const isLast = !!p.last && p.last.channel === c && p.last.row === r;
        return (
          <g key={`${c}-${r}`}>
            <rect className={inLine(c, r) ? v.win : v.cell} x={inLine(c, r) ? x + 3 : x} y={inLine(c, r) ? y + 3 : y} width={inLine(c, r) ? C - 6 : C} height={inLine(c, r) ? C - 6 : C} />
            {m === "." && c === gate ? <line className={v.shut} x1={x + C / 2} y1={y + 8} x2={x + C / 2} y2={y + C - 8} /> : null}
            {m === "#" ? <><rect x={x + 8} y={y + 8} width={C - 16} height={C - 16} fill={`url(#${hatch})`} /><rect className={v.siltBox} x={x + 8} y={y + 8} width={C - 16} height={C - 16} /></> : null}
            {m === "A" ? <g className={isLast ? v.drop : p.line && !inLine(c, r) ? v.dim : undefined}><rect className={v.stoneA} x={x + 21} y={y + 21} width={C - 42} height={C - 42} /></g> : null}
            {m === "B" ? <g className={isLast ? v.drop : p.line && !inLine(c, r) ? v.dim : undefined}><circle className={v.stoneB} cx={x + C / 2} cy={y + C / 2} r={26} /></g> : null}
            {n !== undefined && (m === "A" || m === "B") ? <text className={v.n} x={x + C - 9} y={y + 21}>{n}</text> : null}
            {isLast && !p.line ? (
              <>
                <rect className={v.last} data-testid="last-move" x={x + 8} y={y + 8} width={C - 16} height={C - 16} />
                <rect className={v.pulse} x={x + 8} y={y + 8} width={C - 16} height={C - 16} />
              </>
            ) : null}
          </g>
        );
      })}
      {pts ? <polyline className={v.winLine} data-testid="win-line" points={`${pts[0]} ${pts[1]}`} /> : null}
    </svg>
  );
}
