import { describe, expect, it } from "vitest";

type Fs = { readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const css = (proc.getBuiltinModule("node:fs") as Fs).readFileSync(`${proc.cwd()}/src/dashboard.css`, "utf8");

describe("the Arena fits a phone", () => {
  it("lets every box shrink and every long name wrap, so nothing scrolls the page sideways", () => {
    expect(css).toMatch(/\.e-arena \{ overflow-wrap: anywhere; \}/);
    expect(css).toMatch(/:where\(\.e-arena \*\) \{ min-width: 0; \}/);
  });
  it("stacks the stage and the moves in one column until there is room for two", () => {
    expect(css).toMatch(/\.e-arena-cols \{[^}]*grid-template-columns: minmax\(0, 1fr\);/);
    expect(css).toMatch(/@media \(min-width: 900px\) \{ \.e-arena-cols/);
  });
});

describe("the Arena's wrapping is a default a board may override", () => {
  it("no rule forces every box inside a game page to break its words", () => {
    // a universal `.e-arena * { overflow-wrap }` split "29" over two lines on a board whose own style kept it whole
    const forced = css.match(/[^{}]*\.e-arena[^{},]*\*[^{}]*\{[^}]*(overflow-wrap|word-break)[^}]*\}/g);
    expect(forced).toBeNull();
  });
});
