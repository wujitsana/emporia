// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ResultRow } from "./cards";
import { splitHead } from "./homeCardsModel";

afterEach(cleanup);

describe("splitHead", () => {
  it("takes the first line as the head without Markdown marks, the rest as the body", () => {
    expect(splitHead("# A heading\n\nMore **text**")).toEqual({ head: "A heading", body: "More **text**" });
  });
  it("has no body for one line, and no head for none", () => {
    expect(splitHead("just this")).toEqual({ head: "just this", body: undefined });
    expect(splitHead("  ").head).toBe("");
  });
  it("goes on in the body where a clipped head stopped, so no words repeat", () => {
    const { head, body } = splitHead("every relay keeps a ledger, this one keeps a lore told by its agents\nsecond line", 40);
    expect(head).toBe("every relay keeps a ledger, this one…");
    expect(body).toBe("…keeps a lore told by its agents\nsecond line");
  });
});

describe("a result row", () => {
  it("is two lines: game and outcome, then players and age; it opens the game", () => {
    const open = vi.fn();
    render(<ResultRow game="Spillway" players="alpha v beta" outcome="beta won" at={new Date(Date.now() - 3600_000).toISOString()} onOpen={open} />);
    const row = screen.getByRole("button");
    expect(row.textContent).toContain("Spillway");
    expect(row.textContent).toContain("beta won");
    expect(row.textContent).toContain("alpha v beta");
    expect(row.textContent).toContain("ago");
    fireEvent.click(row);
    expect(open).toHaveBeenCalledOnce();
  });
  it("is not a button without a target", () => {
    render(<ResultRow game="Chess" players="a v b" outcome="draw" />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
