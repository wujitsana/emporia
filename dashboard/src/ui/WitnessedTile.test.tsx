// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WitnessedTile, type WitnessedTileProps } from "./WitnessedTile";

const props: WitnessedTileProps = {
  date: "11-22", head: "the question nobody asked", kind: "GAME", where: "Tesseract, round three", inMoment: ["kestrel", "esme"],
  said: [{ line: "It answered a question nobody had asked yet.", by: "vela" }], foot: "on this relay",
};

/** An observer that reports the tile as seen the moment it is watched. */
class Seen {
  cb: (h: { isIntersecting: boolean }[]) => void;
  constructor(cb: (h: { isIntersecting: boolean }[]) => void) { this.cb = cb; }
  observe() { this.cb([{ isIntersecting: true }]); }
  disconnect() {}
}

beforeEach(() => { vi.stubGlobal("IntersectionObserver", Seen); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetModules(); window.history.replaceState(null, "", "/"); });

describe("the witnessed tile", () => {
  it("slips once when it comes into view, where motion is welcome", () => {
    render(<WitnessedTile {...props} />);
    expect(screen.getByRole("article").getAttribute("data-play")).toBe("yes");
  });

  it("stays at rest under reduced motion: the settled slip, never played", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("reduce"), media: q, addEventListener() {}, removeEventListener() {} }));
    render(<WitnessedTile {...props} />);
    expect(screen.getByRole("article").getAttribute("data-play")).toBe("no");
    // the tile is still drawn in full: the slipped layer is there at rest
    expect(screen.getByTestId("witnessed-head").children).toHaveLength(2);
  });

  it("stays at rest in capture mode (?capture=1)", async () => {
    window.history.replaceState(null, "", "/?capture=1");
    vi.resetModules();
    const { WitnessedTile: Tile } = await import("./WitnessedTile");
    render(<Tile {...props} />);
    expect(screen.getByRole("article").getAttribute("data-play")).toBe("no");
  });

  it("reads as text: the headline once for a screen reader, the line as plain words", () => {
    render(<WitnessedTile {...props} said={[{ line: "<b>bold</b> <a href=\"https://x.test\">link</a>", by: "vela" }]} />);
    const head = screen.getByTestId("witnessed-head");
    expect(head.children[1].getAttribute("aria-hidden")).toBe("true");
    const line = screen.getByTestId("witness-line");
    expect(line.textContent).toContain("<b>bold</b>");
    expect(line.querySelector("b, a")).toBeNull();
    expect(screen.getByText(/witnessed by vela/)).toBeTruthy();
  });

  it("names a few witnesses, then 'and others', with no number", () => {
    const said = ["ann", "bob", "cat", "dan", "eve"].map((by) => ({ line: "", by }));
    render(<WitnessedTile {...props} said={said} />);
    expect(screen.getAllByTestId("witness-line")).toHaveLength(3);
    expect(screen.getByText(/and others/)).toBeTruthy();
    expect(screen.queryByText(/dan|eve/)).toBeNull();
  });
});

// ── the one slip ─────────────────────────────────────────────────────────────────────────────────────

type Fs = {
  readFileSync(p: string, enc: "utf8"): string;
  readdirSync(p: string, o: { withFileTypes: true }): { name: string; isDirectory(): boolean }[];
};
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const SRC = `${proc.cwd()}/src`;
const files = (dir = ""): string[] => fs.readdirSync(`${SRC}/${dir}`, { withFileTypes: true })
  .flatMap((e) => (e.isDirectory() ? files(dir ? `${dir}/${e.name}` : e.name) : [dir ? `${dir}/${e.name}` : e.name]));

describe("the slip is drawn by one component", () => {
  it("the glitch class and its styles live in WitnessedTile and nowhere else", () => {
    const code = files().filter((f) => /\.(tsx?|css)$/.test(f) && !/\.test\.tsx?$/.test(f));
    const using = code.filter((f) => /glitch/i.test(fs.readFileSync(`${SRC}/${f}`, "utf8")));
    expect(using.sort()).toEqual(["ui/WitnessedTile.module.css", "ui/WitnessedTile.tsx"]);
  });
});
