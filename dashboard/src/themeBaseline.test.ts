/**
 * F-B "before": the resolved value of every `--theme-*` token for the 3 themes x 6 tints, computed from the CSS
 * text as it is today (`ui/kit/global.css`, then `dashboard.css`, the order App.tsx imports them), and compared
 * with `theme.baseline.json`. After F-B the generated CSS must resolve to the same table.
 *
 * "Resolved" means the cascade and `var()` done, and nothing else: the value is the CSS expression the browser
 * would then evaluate (`oklch(from #2ae13f 0.192 calc(c * 0.243) h)`), whitespace made single. That is a stricter
 * check than a rendered color, and a stricter one still than the contrast tests: a rewrite that yields the same
 * color from different text is a change here, and the lead then compares the 2.1 design shots.
 *
 * The cascade is the one a `<body class="e-look theme-X tint-Y">` sees: every top-level rule whose selector is
 * `html`, `body` or `body`/nothing followed by classes, all of them among the body's; the most specific wins, the
 * later one on a tie, `!important` before both. Anything else (descendant selectors, at-rules) is not the
 * body's, and the test says how many rules it set aside so a rewrite that hides tokens in a media query shows.
 *
 * Record afresh (only when the table is meant to change): THEME_BASELINE_RECORD=1 npx vitest run src/themeBaseline.test.ts
 */
import postcss, { type Rule } from "postcss";
import { describe, expect, it } from "vitest";
import { TINTS } from "./themeConfig.ts";

type Fs = { readFileSync(p: string, enc: "utf8"): string; writeFileSync(p: string, d: string): void };
const proc = (globalThis as unknown as {
  process: { cwd(): string; env: Record<string, string | undefined>; getBuiltinModule(m: string): unknown };
}).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const read = (f: string) => fs.readFileSync(`${proc.cwd()}/src/${f}`, "utf8");

const THEMES = ["theme-light", "theme-vivid", "theme-dark"] as const;

interface Decl { prop: string; value: string; important: boolean; spec: number; order: number }

/** A selector that names only the body (or html) and classes: its classes and specificity, else null. */
function bodySelector(sel: string): { classes: string[]; spec: number } | null {
  const m = /^(body|html)?((?:\.[A-Za-z0-9_-]+)*)$/.exec(sel.trim());
  if (!m || (!m[1] && !m[2])) return null;
  const classes = m[2] ? m[2].slice(1).split(".") : [];
  return { classes, spec: classes.length * 10 + (m[1] ? 1 : 0) };
}

/** Every declaration of the top-level rules that can apply to a body with these classes, in cascade order. */
function declarations(files: string[], classSet: string[]): { decls: Decl[]; setAside: number } {
  const decls: Decl[] = [];
  let order = 0;
  let setAside = 0;
  for (const css of files) {
    postcss.parse(css).walkRules((rule: Rule) => {
      if (rule.parent?.type !== "root") {
        if (rule.nodes.some((n) => n.type === "decl" && n.prop.startsWith("--theme-"))) setAside += 1;   // defines one
        return;
      }
      for (const raw of rule.selectors) {
        const sel = bodySelector(raw);
        if (!sel || !sel.classes.every((c) => classSet.includes(c))) continue;
        rule.walkDecls((d) => {
          if (d.parent === rule && d.prop.startsWith("--")) {
            decls.push({ prop: d.prop, value: d.value, important: d.important === true, spec: sel.spec, order: order++ });
          }
        });
      }
    });
  }
  return { decls, setAside };
}

function cascade(decls: Decl[]): Map<string, string> {
  const win = new Map<string, Decl>();
  for (const d of decls) {
    const cur = win.get(d.prop);
    const beats = !cur || (d.important !== cur.important ? d.important : d.spec !== cur.spec ? d.spec > cur.spec : d.order > cur.order);
    if (beats) win.set(d.prop, d);
  }
  return new Map([...win].map(([k, v]) => [k, v.value]));
}

/** Replace each `var(--x[, fallback])` by the cascaded value of --x (or the fallback), until none is left. */
function resolve(value: string, props: Map<string, string>, depth = 0): string {
  if (depth > 12) throw new Error(`var() loop in ${value}`);
  let out = "";
  let i = 0;
  while (i < value.length) {
    const at = value.indexOf("var(", i);
    if (at < 0) { out += value.slice(i); break; }
    out += value.slice(i, at);
    let d = 1;
    let j = at + 4;
    while (j < value.length && d > 0) { d += value[j] === "(" ? 1 : value[j] === ")" ? -1 : 0; j += 1; }
    const inner = value.slice(at + 4, j - 1);
    const comma = inner.indexOf(",");
    const name = (comma < 0 ? inner : inner.slice(0, comma)).trim();
    const fallback = comma < 0 ? undefined : inner.slice(comma + 1).trim();
    const found = props.get(name) ?? fallback;
    out += found === undefined ? `var(${name})` : resolve(found, props, depth + 1);
    i = j;
  }
  return out.replace(/\s+/g, " ").trim();
}

export type Table = Record<string, Record<string, string>>;

/** `{"theme-dark tint-blue": {"--theme-background": "oklch(from #0047ff ...)", ...}}` for a body with `extra` classes. */
export function themeTable(files: string[], extra: string[] = []): { table: Table; setAside: number } {
  const table: Table = {};
  let setAside = 0;
  for (const theme of THEMES) for (const tint of TINTS) {
    const { decls, setAside: n } = declarations(files, [...extra, theme, tint]);
    setAside = n;
    const props = cascade(decls);
    const row: Record<string, string> = {};
    for (const name of [...props.keys()].filter((k) => k.startsWith("--theme-")).sort()) {
      row[name] = resolve(props.get(name)!, props);
    }
    table[`${theme} ${tint}`] = row;
  }
  return { table, setAside };
}

const KIT = read("ui/kit/global.css");
const DASH = read("dashboard.css");
// F-B: the theme blocks moved out of both files into the generated one, which global.css imports first.
const GEN = read("theme/theme.generated.css");

/** The two bodies the CSS themes: the app's (`e-look`, both files) and the kit's own (global.css alone). */
export function currentBaseline() {
  const app = themeTable([GEN, KIT, DASH], ["e-look"]);
  const kit = themeTable([GEN, KIT]);
  return { app: app.table, kit: kit.table, _setAside: { app: app.setAside, kit: kit.setAside } };
}

describe("the resolver", () => {
  it("takes the most specific rule, the later on a tie, var() and its fallback", () => {
    const css = `
      body { --a: 1; --b: var(--a); --c: var(--missing, 7); --theme-x: var(--b)   var(--c); }
      body.t { --a: 2; }
      .t { --a: 3; }
      body.t.u { --theme-y: calc(var(--a) * 2); }
      .t .u { --theme-z: no; }
      @media print { body.t { --theme-w: no; } }
    `;
    const { decls, setAside } = declarations([css], ["t", "u"]);
    const props = cascade(decls);
    expect(resolve(props.get("--theme-x")!, props)).toBe("2 7");
    expect(resolve(props.get("--theme-y")!, props)).toBe("calc(2 * 2)");
    expect(props.has("--theme-z")).toBe(false);
    expect(props.has("--theme-w")).toBe(false);
    expect(setAside).toBe(1);
    expect(declarations([css], ["u"]).decls.some((d) => d.prop === "--theme-y")).toBe(false);
  });
});

describe("theme.baseline.json", () => {
  const now = currentBaseline();

  it("is recorded when asked", () => {
    if (proc.env.THEME_BASELINE_RECORD) {
      fs.writeFileSync(`${proc.cwd()}/src/theme.baseline.json`, JSON.stringify(now, null, 1) + "\n");
    }
    expect(Object.keys(now.app)).toHaveLength(THEMES.length * TINTS.length);
  });

  it("covers every theme and tint and the tokens the look reads", () => {
    const want = JSON.parse(read("theme.baseline.json")) as typeof now;
    expect(Object.keys(want.app)).toEqual(Object.keys(now.app));
    for (const row of Object.values(want.app)) {
      for (const t of ["--theme-background", "--theme-text", "--theme-border", "--theme-focused-foreground", "--theme-button-text"]) {
        expect(row[t], t).toBeTruthy();
      }
      expect(Object.values(row).some((v) => v.includes("var("))).toBe(false);   // every var() resolved
    }
  });

  it("resolves to the recorded table, app and kit", () => {
    const want = JSON.parse(read("theme.baseline.json")) as typeof now;
    expect(now.app).toEqual(want.app);
    expect(now.kit).toEqual(want.kit);
  });

  it("sets aside no rule that holds a --theme- token (none sits in a media query or a layer)", () => {
    expect(now._setAside).toEqual({ app: 0, kit: 0 });
  });
});
