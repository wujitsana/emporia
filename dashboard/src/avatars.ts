// Emporia agent pictures. One pure function from the agent's stable id (64 hex chars) to an SVG string:
//   tokenAvatar(id)   Rooms (5 agents in 16), Strata (5 in 16) or Seal (2 in 16), flat shapes, no strokes except one
//                     hairline on a near-white tile; the profile picture and the ERC-8004 registration image. The other 4 in
//                     16 are the Cube family's place: until Cube ships they draw Rooms or Strata, alternating by the id.
// Rooms: a room seen from inside, with wide, tall and square far walls, sometimes a second frame halfway in, and no color on
// three walls. Strata: layered edges (twelve profiles, eight layer orders, diagonal turns); an edge that would leave a sliver is
// drawn smaller (same kind, a lower amplitude), never flipped or flattened. Seal: one of 24 plates parted into two fields that
// change places where the plate crosses the parting line, with one stud.
// Twelve ground-and-lead modes, seven tint families (cream is the seventh), and an edge rule: no color holds much more than
// half of a picture's edge, so on any page part of the outline stays visible. The rule comes from the shapes, not a border.
// Integer math and literal tables only; avatars.py produces the same bytes (see tests/fixtures/avatar_vectors.json).
//
// Cube is saved for the next release. Every random draw below is the one the full design makes (Rooms 5/16, Strata 5/16,
// Cube 4/16, Seal 2/16), and a Cube id draws a fallback with its own bytes, so turning Cube on changes only the Cube ids' pictures.

import { COMPANIONS } from "./palette";
import { TINTS } from "./themeConfig";

// ---- palette: the dashboard's palette (palette.ts), with exactly the colors its themes show ----------------------------------
// ink = the dark theme's page background, paper = the light theme's page background, deep = the light theme's accent (the
// tint's deep companion), bright = the dark theme's accent (its light companion; green is pinned to the video's green as players show it, #2ae13f).
// avatars.test.ts holds these rows to the theme code, so they cannot drift.
//            tint       ink        paper      deep       bright    light tint?
export const TINT: (string | number)[][] = [
  ["#2ae13f", "#001b00", "#ebfaea", "#006c00", "#2ae13f", 1], // green
  ["#0047ff", "#051232", "#ecf6ff", "#005e8b", "#69cdff", 0], // blue
  ["#b00331", "#250a0c", "#fff0f0", "#7d0022", "#ffbeff", 0], // crimson
  ["#ff7a12", "#240d02", "#fff2ea", "#5f3a22", "#ffad33", 1], // orange
  ["#7d3c98", "#1a0f20", "#f9f2fc", "#431655", "#dc97fb", 0], // purple
  ["#888888", "#141414", "#ececec", "#555555", "#b7b7b7", 1], // charcoal
];
// The companions per tint, [light, deep], in the same order: the accents come from these.
export const FAMILY: string[][] = TINTS.map((t) => [COMPANIONS[t].light, COMPANIONS[t].deep]);
// Cream, the seventh tint family: its five colors and nothing else. Not in the theme yet: this table moves to theme/tokens.ts
// (and the avatars.test.ts row check covers it) with the cream tint. Cream has no deep shade, so its ink stands in for it.
export const CREAM = { gold: "#f5c518", ink: "#241b00", page: "#feffef", pastel: "#f2e49a", panel: "#e2d48a" };

// The seven tint rows the pictures draw from: TINT, then cream; the last column is a spare shade for a color used twice.
const TINT7: (string | number)[][] = TINT.map((r, i) => r.concat([i === 0 ? FAMILY[0][0] : ""]))
  .concat([[CREAM.gold, CREAM.ink, CREAM.page, CREAM.ink, CREAM.pastel, 1, CREAM.panel]]);
const FAMILY7: string[][] = FAMILY.concat([[CREAM.gold, CREAM.ink]]);

export function idBytes(id: string): number[] {
  const b: number[] = [];
  for (let i = 0; i < 32; i++) b.push(parseInt(id.substr(i * 2, 2), 16));
  return b;
}
const SVG_OPEN = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">';
export function fill(color: string, d: string): string { return d ? '<path fill="' + color + '" d="' + d + '"/>' : ""; }
export function ground(color: string): string { return fill(color, "M0 0h32v32H0z"); }
// Closes the SVG. A tile on a near-white (paper) ground gets a thin ink outline, so it does not vanish on a light page.
function close(col: (string | number)[]): string {
  return (col[4] ? '<path fill="none" stroke="' + col[3] + '" stroke-opacity=".5" stroke-width=".5" d="M.25 .25h31.5v31.5h-31.5z"/>' : "") + "</svg>";
}

// The color's luma, 2126 R + 7152 G + 722 B on the 0-255 values (integer: avatars.py does the same).
function luma(h: string): number { return 2126 * parseInt(h.slice(1, 3), 16) + 7152 * parseInt(h.slice(3, 5), 16) + 722 * parseInt(h.slice(5, 7), 16); }
export function isqrt(v: number): number { let r = 0; while ((r + 1) * (r + 1) <= v) r++; return r; }
const CHARCOAL = 5;
const GUEST_GAP = 765000;   // the accent's luma must differ from the ground by 30% of the full range (2,550,000)
const GUEST_GAP2 = 382500;  // and from every other color of the picture by 15%
const MID = 1275000;        // the ground's luma at the 50% midpoint: above it the ground is light
const SPLIT_GAP = 255000;   // the ground's second tone lies 10% clear of the ground
const gap = (c: string, r: string) => Math.abs(luma(c) - luma(r));

// Twelve ground-and-lead modes; -1 marks the guest's place. [ground, lead, second, third], then 1 = outline (near-white ground).
function modeRow(f: string[], mode: number): (string | number)[] {
  if (mode === 0) return [f[1], f[4], -1, f[2], 0];       // ink ground, bright leads
  if (mode === 1) return [f[1], -1, f[4], f[2], 0];       // ink ground, guest leads
  if (mode === 2) return [f[2], f[3], -1, f[1], 1];       // paper ground, deep leads
  if (mode === 3) return [f[2], f[1], f[3], -1, 1];       // paper ground, ink leads
  if (mode === 4) return f[5] ? [f[0], f[1], f[2], -1, 0] : [f[0], f[2], f[1], -1, 0]; // tint ground
  if (mode === 5) return [-1, f[1], f[2], f[4], 0];       // a light guest as ground, ink leads
  if (mode === 6) return [f[3], f[4], -1, f[1], 0];       // deep ground, bright leads
  if (mode === 7) return [f[4], f[3], -1, f[1], 0];       // bright ground, deep leads
  if (mode === 8) return [f[3], f[2], f[4], -1, 0];       // deep ground, paper leads
  if (mode === 9) return f[5] ? [f[0], -1, f[1], f[2], 0] : [f[0], -1, f[2], f[1], 0]; // tint ground, guest leads
  if (mode === 10) return [-1, f[2], f[4], f[1], 0];      // a deep guest as ground, paper leads
  return [f[2], -1, f[3], f[1], 1];                       // paper ground, guest leads
}
// The guest: another tint's companion (30% of luma clear of the reference color, 15% of the others), picked by b[2].
// Ground light (luma over MID) -> the deep tone, else the light one. Else charcoal if clear; else a hue clear of the first
// color only; else the tint's own deep or bright shade; else the candidate with the largest smallest gap.
function guest7(t: number, f: string[], others: string[], pick: number): string {
  const tone = luma(others[0]) >= MID ? 1 : 0;
  const clear = (c: string) => gap(c, others[0]) >= GUEST_GAP && others.slice(1).every((r) => gap(c, r) >= GUEST_GAP2);
  const hues: string[] = [];
  for (let i = 0; i < 7; i++) if (i !== t && i !== CHARCOAL) hues.push(FAMILY7[i][tone]);
  let ok = hues.filter(clear);
  if (ok.length) return ok[pick % ok.length];
  const gray = FAMILY7[CHARCOAL][tone];
  if (t !== CHARCOAL && clear(gray)) return gray;
  ok = hues.filter((c) => gap(c, others[0]) >= GUEST_GAP);
  if (ok.length) return ok[pick % ok.length];
  ok = [f[3], f[4]].filter((c) => gap(c, others[0]) >= GUEST_GAP);
  if (ok.length) return ok[pick % ok.length];
  let best = "", bestGap = -1;   // the first of the largest smallest gap, as Python's max() takes it
  for (const c of hues.concat([gray, f[3], f[4]])) {
    let m = 2550000;
    for (const r of others) if (gap(c, r) < m) m = gap(c, r);
    if (m > bestGap) { best = c; bestGap = m; }
  }
  return best;
}
// -> [ground, lead, second, third, outline?, partner]. partner: the ground's second tone ("" when the tint has none free).
export function palette(b: number[]): (string | number)[] {
  const t = b[0] % 7, f = TINT7[t] as string[], row = modeRow(f, b[1] % 12);
  const spare = [f[0], f[6], f[4], f[2], f[3]];
  // a color used twice (cream has no deep, green's bright is its tint) gives its second place to a spare shade
  for (let i = 1; i < 4; i++) {
    if (row[i] === -1) continue;
    for (let j = 0; j < i; j++) if (row[j] === row[i]) {
      for (const c of spare) if (c && row.indexOf(c) < 0) { row[i] = c; break; }
      break;
    }
  }
  const others = row.slice(0, 4).filter((c) => c !== -1) as string[];
  const g = guest7(t, f, others, b[2]);
  const col = row.map((c) => (c === -1 ? g : c));
  // the partner: the shade of the tint, not in the picture, nearest in luma to the ground but 10% clear of it
  let partner = "", best = 2550001;
  for (const c of [f[3], f[4], f[0], f[1], f[2], f[6]]) {
    if (!c || col.indexOf(c) >= 0) continue;
    const d = gap(c, col[0] as string);
    if (d >= SPLIT_GAP && d < best) { partner = c; best = d; }
  }
  if (!partner) for (let i = 0; i < 7; i++) for (const c of FAMILY7[i]) {   // every shade of the tint is in use: a companion
    const d = gap(c, col[0] as string);
    if (col.indexOf(c) < 0 && d >= SPLIT_GAP && d < best) { partner = c; best = d; }
  }
  col.push(partner);
  return col;
}

// ---- Rooms: wide and tall far walls, a second frame, and no color on three walls ---------------------------------------------
const ROOM_SIZE = [[6, 6], [8, 8], [10, 10], [4, 4], [10, 6], [6, 10], [12, 8], [8, 12]];
const ROOM_WALLS = [[1, 1, 0, 0], [1, 0, 1, 0], [1, 2, 0, 0], [1, 0, 2, 0], [1, 2, 1, 2], [1, 1, 2, 2], [1, 2, 3, 0], [1, 3, 0, 0],
  [1, 0, 3, 0], [3, 1, 3, 1], [1, 2, 3, 2], [1, 2, 2, 0], [1, 3, 2, 0], [2, 1, 3, 0], [2, 3, 1, 3], [1, 2, 3, 1]];
// the four walls between an outer and an inner frame: top, right, bottom, left
function walls(x0: number, y0: number, x1: number, y1: number, X0: number, Y0: number, X1: number, Y1: number): string[] {
  return [
    "M" + X0 + " " + Y0 + "L" + X1 + " " + Y0 + "L" + x1 + " " + y0 + "L" + x0 + " " + y0 + "z",
    "M" + X1 + " " + Y0 + "L" + X1 + " " + Y1 + "L" + x1 + " " + y1 + "L" + x1 + " " + y0 + "z",
    "M" + X1 + " " + Y1 + "L" + X0 + " " + Y1 + "L" + x0 + " " + y1 + "L" + x1 + " " + y1 + "z",
    "M" + X0 + " " + Y1 + "L" + X0 + " " + Y0 + "L" + x0 + " " + y0 + "L" + x0 + " " + y1 + "z",
  ];
}
export function rooms(id: string): string {
  const b = idBytes(id), col = palette(b) as string[];
  const sz = ROOM_SIZE[b[3] % 8], hx = sz[0], hy = sz[1], h = hx < hy ? hx : hy;
  let cx = [8, 12, 16, 20, 24][b[4] % 5], cy = [8, 12, 16, 20, 24][b[5] % 5];
  cx = cx < hx + 2 ? hx + 2 : cx > 30 - hx ? 30 - hx : cx;
  cy = cy < hy + 2 ? hy + 2 : cy > 30 - hy ? 30 - hy : cy;
  const x0 = cx - hx, y0 = cy - hy, x1 = cx + hx, y1 = cy + hy;
  const pat = ROOM_WALLS[b[6] % 16], turn = b[7] % 4;
  const d = ["", "", "", ""];
  const wall = walls(x0, y0, x1, y1, 0, 0, 32, 32);
  for (let i = 0; i < 4; i++) d[pat[(i + turn) % 4]] += wall[i];
  // 1 room in 4 has a second frame halfway in: the far half of each wall takes the color of the wall before it
  const far = ["", "", "", ""];
  if (b[10] % 4 === 0 && h >= 6) {
    const inner = walls(x0, y0, x1, y1, x0 / 2, y0 / 2, (32 + x1) / 2, (32 + y1) / 2);
    for (let i = 0; i < 4; i++) far[pat[(i + turn + 3) % 4]] += inner[i];
  }
  const floor = [2, 1, 3][b[8] % 3];
  far[floor] += "M" + x0 + " " + y0 + "H" + x1 + "V" + y1 + "H" + x0 + "z";
  const m = b[9] % 12, r = h / 2, t = h >> 2, q = r >> 1;
  const box = (x: number, y: number, w: number, hh: number) => "M" + x + " " + y + "h" + w + "v" + hh + "h-" + w + "z";
  const disc = (x: number, y: number, rr: number, c: string) => '<circle cx="' + x + '" cy="' + y + '" r="' + rr + '" fill="' + c + '"/>';
  let mark = "";
  if (m === 1) mark = disc(cx, cy, r, col[0]);
  if (m === 2) mark = fill(col[0], "M" + cx + " " + (cy - r) + "L" + (cx + r) + " " + cy + "L" + cx + " " + (cy + r) + "L" + (cx - r) + " " + cy + "z");
  if (m === 3) mark = fill(col[0], box(cx - r, cy - r, h, h));
  if (m === 4) mark = disc(cx, cy, r, col[0]) + disc(cx, cy, q, col[floor]);
  if (m === 5) mark = fill(col[0], box(cx - t, y0, 2 * t, 2 * hy) + box(x0, cy - t, 2 * hx, 2 * t));
  if (m === 6) mark = fill(col[0], box(cx - r, cy, h, hy));
  if (m === 7) mark = fill(col[0], box(x0, y0, hx, hy) + box(cx, cy, hx, hy));
  if (m === 8) mark = fill(col[0], "M" + x0 + " " + y1 + "L" + x1 + " " + y0 + "L" + x1 + " " + y1 + "z");
  if (m === 9) mark = fill(col[0], box(x0, y0 + (hy >> 1), 2 * hx, hy >> 1) + box(x0, cy + (hy >> 1), 2 * hx, hy >> 1));
  if (m === 10) mark = '<path fill="' + col[0] + '" fill-rule="evenodd" d="' + box(cx - r, cy - r, h, h) + box(cx - q, cy - q, 2 * q, 2 * q) + '"/>';
  if (m === 11) mark = disc(cx + hx - r, cy - hy + r, r, col[0]);
  let out = SVG_OPEN + ground(col[0]);
  for (let i = 1; i < 4; i++) out += fill(col[i], d[i]);
  out += fill(col[0], far[0]);
  for (let i = 1; i < 4; i++) out += fill(col[i], far[i]);
  return out + mark + close(col);
}

// ---- Strata: twelve edge profiles, eight layer orders, and the diagonal turns --------------------------------------------------
interface Edge { y: number; kind: number; s: number; v: number; a: number; lv: number }
const STRATA_Y3 = [[7, 15, 23], [6, 13, 22], [10, 17, 24], [8, 18, 25]];
const STRATA_Y2 = [[10, 21], [8, 18], [13, 23], [11, 19]];
const STRATA_ORDER = [[1, 2, 3], [2, 1, 3], [1, 3, 2], [1, 2, 1], [3, 2, 1], [2, 3, 1], [3, 1, 2], [2, 3, 2]];
// Per edge kind (1..11), the amplitudes from the full one down. 8 peak, 9 leaning peak, 10 wave, 11 battlement.
const AMP = [[], [5, 4, 3, 2], [7, 5, 4, 2], [5, 4, 3, 2], [10, 8, 6, 4], [4, 3, 2, 1], [3, 2, 1], [8, 6, 4, 2],
  [9, 7, 5, 3], [8, 6, 4, 3], [10, 8, 6, 4], [4, 3, 2]];
// A profile's height at x = X2 / 2 (X2 odd, 1..63), times 4096, so that everything stays an integer. a: amplitude; s: the lean.
function strataAt(c: Edge, X2: number): number {
  const { y, kind, s, v, a } = c;
  if (kind === 1) return 4096 * (X2 < 2 * [10, 16, 22][(v >> 1) % 3] ? y : y + a * s);
  if (kind === 2) return 4096 * y + 64 * a * s * X2;
  if (kind === 3) return 4096 * (X2 > 22 && X2 < 42 ? y + a * s : y);
  if (kind === 4) return 4096 * y + 2 * a * s * X2 * (64 - X2);
  if (kind === 5) return (X2 >> 4) % 2 ? 4096 * (y - a * s) + 256 * a * s * (X2 & 15) : 4096 * y - 256 * a * s * (X2 & 15);
  if (kind === 6) return 4096 * (y + a * s * (X2 >> 4));
  if (kind === 7) return X2 > 32 - 2 * a && X2 < 32 + 2 * a ? 4096 * y - s * 2048 * isqrt(4 * a * a - (X2 - 32) * (X2 - 32)) : 4096 * y;
  if (kind === 8) return 4096 * y - 128 * a * s * (X2 < 32 ? X2 : 64 - X2);
  if (kind === 9) {                                    // the peak stands at x = 8 or x = 24
    const X = (v >> 1) % 2 ? 64 - X2 : X2;
    return 4096 * y - s * (X < 16 ? 256 * a * X : Math.floor((4096 * a * (64 - X)) / 48));
  }
  if (kind === 10) return X2 < 32 ? 4096 * y - 8 * a * s * X2 * (32 - X2) : 4096 * y + 8 * a * s * (X2 - 32) * (64 - X2);
  if (kind === 11) return X2 > 8 && ((X2 - 8) >> 4) % 2 === 0 && X2 < 56 ? 4096 * (y - a * s) : 4096 * y;
  return 4096 * y;
}
// A profile fits when it stays 3 units inside the tile and 3 units below the layer above it, all the way across.
function strataFits(c: Edge, above: Edge | null): boolean {
  for (let X2 = 1; X2 < 64; X2 += 2) {
    const p = strataAt(c, X2);
    if (p < 12288 || p > 118784) return false;
    if (above && p - strataAt(above, X2) < 12288) return false;
  }
  return true;
}
function strataEdge(c: Edge): string {
  const { y, kind, s, v, a } = c;
  if (kind === 1) return "H" + [10, 16, 22][(v >> 1) % 3] + "V" + (y + a * s) + "H32";       // one step
  if (kind === 2) return "L32 " + (y + a * s);                                               // slope
  if (kind === 3) return "H11v" + a * s + "h10v" + -a * s + "H32";                           // notch or block
  if (kind === 4) return "Q16 " + (y + a * s) + " 32 " + y;                                  // sag or swell
  if (kind === 5) return "l8 " + -a * s + "l8 " + a * s + "l8 " + -a * s + "l8 " + a * s;    // zigzag
  if (kind === 6) return "h8v" + a * s + "h8v" + a * s + "h8v" + a * s + "h8";               // cascade
  if (kind === 7) return "H" + (16 - a) + "a" + a + " " + a + " 0 0 " + (s > 0 ? 1 : 0) + " " + 2 * a + " 0H32"; // weir crest or basin
  if (kind === 8) return "L16 " + (y - a * s) + "L32 " + y;                                  // peak
  if (kind === 9) return "L" + ((v >> 1) % 2 ? 24 : 8) + " " + (y - a * s) + "L32 " + y;     // leaning peak
  if (kind === 10) return "q8 " + -a * s + " 16 0t16 0";                                     // wave
  if (kind === 11) return "h4v" + -a * s + "h8v" + a * s + "h8v" + -a * s + "h8v" + a * s + "h4"; // battlement
  return "H32";                                                                              // level
}
// Layers are tried in order, each at full amplitude first. When a layer fits at no amplitude (the layers above left it no
// room), the layers above are tried one step smaller before anything else; only if no combination fits does a layer lie level.
function strataPlan(kinds: number[], ys: number[], vs: number[]): Edge[] {
  const n = ys.length;
  const options = (i: number): Edge[] => {
    const kind = kinds[i], y = ys[i], v = vs[i], s = v % 2 ? -1 : 1;
    return kind ? AMP[kind].map((a, lv) => ({ y, kind, s, v, a, lv })) : [{ y, kind: 0, s: 1, v: 0, a: 0, lv: 0 }];
  };
  const solve = (i: number, above: Edge | null): Edge[] | null => {
    if (i === n) return [];
    for (const c of options(i)) {
      if (!strataFits(c, above)) continue;
      const rest = solve(i + 1, c);
      if (rest) return [c].concat(rest);
    }
    return null;
  };
  const sol = solve(0, null);
  if (sol) return sol;
  const out: Edge[] = [];
  let above: Edge | null = null;
  for (let i = 0; i < n; i++) {
    let c: Edge = { y: ys[i], kind: 0, s: 1, v: 0, a: 0, lv: 0 };
    if (kinds[i]) for (const t of options(i)) if (strataFits(t, above)) { c = t; break; }
    out.push(c);
    above = c;
  }
  return out;
}
export function strata(id: string): string {
  const b = idBytes(id), col = palette(b) as string[];
  const n = 2 + (b[4] % 2);
  const ys = (n === 3 ? STRATA_Y3 : STRATA_Y2)[b[5] % 4].slice(0, n), order = STRATA_ORDER[b[6] % 8];
  const kinds: number[] = [], vs: number[] = [];
  for (let i = 0; i < n; i++) { kinds.push(b[7 + i] % 12); vs.push(b[10 + i]); }
  const plan = strataPlan(kinds, ys, vs);
  const turn = (b[3] % 8) * 45, wide = turn % 90;       // a diagonal turn draws past the tile, so the corners stay filled
  let out = "";
  for (let i = 0; i < n; i++) {
    out += fill(col[order[i]], wide ? "M-8 " + ys[i] + "H0" + strataEdge(plan[i]) + "H40V40H-8z" : "M0 " + ys[i] + strataEdge(plan[i]) + "V32H0z");
  }
  if (b[13] % 3 === 0) out += '<circle cx="' + [8, 16, 24][b[14] % 3] + '" cy="' + (ys[0] - 5) + '" r="' + (2 + (b[15] % 2)) + '" fill="' + col[order[1]] + '"/>';
  return SVG_OPEN + ground(col[0]) + (turn ? '<g transform="rotate(' + turn + ' 16 16)">' + out + "</g>" : out) + close(col);
}

// ---- Seal: 24 plates, parted into two fields like a shield, with one stud. No strokes ------------------------------------------
const PLATES = [
  "M3 16a13 13 0 1 0 26 0a13 13 0 1 0-26 0z", "M4 4h24v24H4z", "M16 1L31 16L16 31L1 16z", "M10 3h12l7 7v12l-7 7H10l-7-7V10z",
  "M4 29V15a12 12 0 0 1 24 0V29z", "M4 4h24v13L16 29L4 17z", "M16 2l12 7v14l-12 7L4 23V9z", "M4 4h17l7 7v17H4z",
  "M4 28V15L16 3L28 15V28z", "M4 3h24v14a12 12 0 0 1-24 0z", "M4 4h24v24H11l-7-7z", "M0 6h32v20H0z", "M6 0h20v32H6z",
  "M-2 16a18 18 0 1 0 36 0a18 18 0 1 0-36 0z",
  "M8 4h16a4 4 0 0 0 4 4v16a4 4 0 0 0-4 4H8a4 4 0 0 0-4-4V8a4 4 0 0 0 4-4z", "M11 4h17v24H4V11z", "M4 4h24v17l-7 7H4z",
  "M4 4h13l12 12l-12 12H4z", "M28 4H15L3 16l12 12h13z",
  "M9 4h14a5 5 0 0 1 5 5v14a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V9a5 5 0 0 1 5-5z", "M10 7h12a9 9 0 0 1 0 18H10a9 9 0 0 1 0-18z",
  "M16 2L29 12L24 28H8L3 12z", "M4 4h12a12 12 0 0 1 0 24H4z", "M9 4h14l7 12l-7 12H9L2 16z",
];
// The parting line, over the whole tile. Every part holds between 44% and a half of the tile's edge.
const PARTS = [
  "M16 0h16v32H16z", "M0 16h32v16H0z", "M0 0L32 32H0z", "M32 0V32H0z", "M0 0h32v13H0z", "M0 19h32v13H0z", "M0 0h13v32H0z",
  "M19 0h13v32H19z", "M0 0h16v16H0zM16 16h16v16H16z", "M16 0h16v16H16zM0 16h16v16H0z", "M0 0h28L0 28z",
  "M32 32H4L32 4z", "M16 2L46 32H-14z", "M-14 0H46L16 30z", "M0 0h16L32 16v16H16L0 16z",
  "M32 0H16L0 16v16h16L32 16z",
];
// One path draws the whole seal: the part and the plate together under the even-odd rule, so the two colors change places
// where the plate crosses the parting line (counterchange). No clip, no ids.
export function seal(id: string): string {
  const b = idBytes(id), col = palette(b) as string[];
  const node = b[14] % 9, nx = 10 + 6 * (node % 3), ny = 10 + 6 * ((node / 3) | 0), r = 3 + (b[16] % 2), shape = b[6] % 4;
  const studColor = col[b[15] % 2 ? 3 : 2];
  let stud = '<circle cx="' + nx + '" cy="' + ny + '" r="' + r + '" fill="' + studColor + '"/>';
  if (shape === 2) stud = fill(studColor, "M" + nx + " " + (ny - r) + "l" + r + " " + r + "l" + -r + " " + r + "l" + -r + " " + -r + "z");
  if (shape === 3) stud = fill(studColor, "M" + (nx - r) + " " + (ny - r) + "h" + 2 * r + "v" + 2 * r + "h" + -2 * r + "z");
  const plate = b[3] % 24;
  let part = b[5] % 16;
  if ((part === 12 || part === 13) && (plate === 4 || plate === 5 || plate === 8 || plate === 9)) part -= 10; // the wedge would nearly repeat the plate
  return SVG_OPEN + ground(col[0]) + '<path fill="' + col[1] + '" fill-rule="evenodd" d="' + PARTS[part] + PLATES[plate] + '"/>'
    + stud + close(col);
}

// ---- the families ------------------------------------------------------------------------------------------------------------
// Of 16 agents (the id's last byte mod 16): Rooms 5, Strata 5, Seal 2, and 4 for the Cube family, which is not drawn yet.
// A Cube place draws Rooms or Strata, alternating by the last byte's high nibble (a draw nothing else uses), so a Cube id's
// own bytes feed the picture and every other id draws what the full design draws. Cube turns on by replacing `cubeFallback`.
function cubeFallback(id: string): string { return (idBytes(id)[31] >> 4) % 2 ? strata(id) : rooms(id); }
const DRAWERS = [rooms, strata, cubeFallback, rooms, strata, seal, cubeFallback, rooms, strata, cubeFallback, rooms, strata, seal, cubeFallback, rooms, strata];
export function tokenAvatar(id: string): string {
  return DRAWERS[idBytes(id)[31] % 16](id);
}
