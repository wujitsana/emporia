import { describe, expect, it } from "vitest";
import { cardLooks, cardLooksJson, DEFAULT_LOOK, lookName } from "./cardLooks";

type Fs = { readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const readFileSync = (p: string) => (proc.getBuiltinModule("node:fs") as Fs).readFileSync(p, "utf8");
const FILE = `${proc.cwd()}/../src/emporia/data/card_looks.json`;

describe("card looks", () => {
  it("the committed file is the one the tokens make (npm run build:theme)", () => {
    expect(readFileSync(FILE)).toBe(cardLooksJson());
  });
  it("names every theme and tint, and the default is one of them", () => {
    const looks = cardLooks();
    expect(Object.keys(looks)).toHaveLength(28);
    expect(looks[DEFAULT_LOOK]).toBeDefined();
    expect(lookName("theme-dark", "tint-blue")).toBe("dark-blue");
    expect(looks["pastel-green"]).toMatchObject({ bg: "#b9f5c3", ink: "#000000" });
  });
});
