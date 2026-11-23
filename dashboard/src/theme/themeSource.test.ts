/**
 * The theme has one source (tokens.ts), and two tests hold everything else to it.
 *
 * - `theme.generated.css` is what `npm run build:theme` writes from the tokens; a stale file fails here.
 * - R5: no literal color (hex, rgb, hsl) outside `theme/`, `badges/color.ts` and test files: a component takes
 *   a token. Today's offenders are in `colorLiterals.baseline.json`, per file, and that list can only shrink:
 *   a file that gains a literal fails, and one that loses some fails until its count is lowered (or the entry
 *   removed). Record afresh after cleaning: COLOR_LITERALS_RECORD=1 npx vitest run src/theme/themeSource.test.ts
 */
import { describe, expect, it } from "vitest";
import { themeCss } from "./emitCss.ts";

type Fs = {
  readFileSync(p: string, enc: "utf8"): string;
  writeFileSync(p: string, d: string): void;
  readdirSync(p: string, o: { withFileTypes: true }): { name: string; isDirectory(): boolean }[];
};
const proc = (globalThis as unknown as {
  process: { cwd(): string; env: Record<string, string | undefined>; getBuiltinModule(m: string): unknown };
}).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const SRC = `${proc.cwd()}/src`;
const BASELINE = `${SRC}/theme/colorLiterals.baseline.json`;

/** Source files (relative to src/) that may hold a literal color, apart from the theme itself. */
const isChecked = (rel: string) =>
  /\.(ts|tsx|css)$/.test(rel) && !rel.startsWith("theme/") && rel !== "badges/color.ts" && !/\.test\.(ts|tsx)$/.test(rel);

function files(dir = ""): string[] {
  return fs.readdirSync(`${SRC}/${dir}`, { withFileTypes: true }).flatMap((e) => {
    const rel = dir ? `${dir}/${e.name}` : e.name;
    return e.isDirectory() ? files(rel) : [rel];
  });
}

const HEX = /(?<![\w&#-])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})(?![\w-])/g;
const FUNC = /(?<![\w-])(?:rgba?|hsla?)\(/g;

/** The code without its comments (a hex in a comment is prose; a `//` inside a string such as a URL is kept). */
function stripComments(src: string): string {
  return src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`\w])\/\/[^\n]*/g, "$1");
}

export function literalColors(src: string): number {
  const code = stripComments(src);
  return (code.match(HEX)?.length ?? 0) + (code.match(FUNC)?.length ?? 0);
}

function offenders(): Record<string, number> {
  const out: Record<string, number> = {};
  for (const rel of files().filter(isChecked).sort()) {
    const n = literalColors(fs.readFileSync(`${SRC}/${rel}`, "utf8"));
    if (n > 0) out[rel] = n;
  }
  return out;
}

describe("theme.generated.css", () => {
  it("is what npm run build:theme writes from tokens.ts", () => {
    expect(fs.readFileSync(`${SRC}/theme/theme.generated.css`, "utf8")).toBe(themeCss());
  });
});

describe("R5: no literal colors outside the theme", () => {
  it("finds a hex, rgb(a) or hsl(a) color and nothing else", () => {
    expect(literalColors("a { color: #fff; b: #12345678; c: rgb(1 2 3); d: hsla(1, 2%, 3%, 1) }")).toBe(4);
    expect(literalColors("/* #fff rgb(1) */ // #000\nconst x = `&#39;` + \"a#b\"; id=#main; var(--c-1)")).toBe(0);
  });

  it("holds today's offenders to a list that can only shrink", () => {
    const now = offenders();
    if (proc.env.COLOR_LITERALS_RECORD) fs.writeFileSync(BASELINE, JSON.stringify(now, null, 1) + "\n");
    const was = JSON.parse(fs.readFileSync(BASELINE, "utf8")) as Record<string, number>;
    const grew = Object.entries(now).filter(([f, n]) => n > (was[f] ?? 0)).map(([f, n]) => `${f}: ${was[f] ?? 0} -> ${n}`);
    const shrank = Object.entries(was).filter(([f, n]) => (now[f] ?? 0) < n).map(([f, n]) => `${f}: ${n} -> ${now[f] ?? 0}`);
    expect(grew, "a new literal color: use a token (theme/tokens.ts)").toEqual([]);
    expect(shrank, "fewer literals: lower the baseline (COLOR_LITERALS_RECORD=1)").toEqual([]);
  });
});
