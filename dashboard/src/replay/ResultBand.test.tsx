// @vitest-environment jsdom
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ResultBand } from "./ResultBand";
import f from "./frame.module.css";

describe("ResultBand", () => {
  const band = (words: string) => render(<ResultBand>{words}</ResultBand>).container.querySelector('p[role="status"]')!;

  it("a short result keeps the pixel lettering; one too long for a phone's line is set plain, words unchanged", () => {
    expect(band("Winner: looker").classList.contains(f.bandLong)).toBe(false);
    const long = band("esme wins with four in a line");
    expect(long.classList.contains(f.bandLong)).toBe(true);
    expect(long.textContent).toBe("esme wins with four in a line");
  });
});
