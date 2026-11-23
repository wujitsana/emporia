// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Card } from "./HomeCards";
import { ResultRow } from "./cards";
import { splitHead, type CardSpec } from "./homeCardsModel";

afterEach(cleanup);

const plain = (c: Partial<CardSpec>): CardSpec => ({ key: "k", meta: "m", head: "A head", caption: "Ideas", ...c });
const caption = () => document.querySelector(".e-hcard__caption")!;
// The plain caption is the module's class (hashed in the test build): any class beyond the base one.
const isPlain = () => caption().className.split(/\s+/).length > 1;

describe("the filled bar", () => {
  it("is for a result and for a call to copy, not for a topic, an author or a count", () => {
    render(<Card c={plain({ caption: "Ideas" })} />);
    expect(isPlain()).toBe(true);
    cleanup();
    render(<Card c={plain({ caption: "beta won", result: true })} />);
    expect(isPlain()).toBe(false);
    cleanup();
    render(<Card c={plain({ caption: "", copy: "emporia go" })} />);
    expect(isPlain()).toBe(false);
  });
});

describe("a post card", () => {
  it("has its author at the top right and an outlined kind chip, even with no body", () => {
    render(<Card c={plain({ head: "A fine idea", chip: "IDEA", post: true, agent: "bob" })} />);
    expect(document.querySelector(".e-hcard__byline")?.textContent).toContain("bob");
    expect(document.querySelector(".e-hcard__chip")!.className).toContain("e-hcard__chip--outline");
    expect(document.querySelector(".e-hcard__head")?.textContent).toMatch(/A FINE IDEA$/);   // the head decodes on arrival
  });
});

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
