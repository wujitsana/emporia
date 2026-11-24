// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BlessingsCard } from "./BlessingsCard";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

const given = {
  blessing_id: "bls_1", ref: "r".repeat(32), from: "me", to: "kestrel", amount_cents: 3, network: "eip155:84532", transaction: "0xabc",
  note: "<i>for the broken table</i>", for: "post:pst_abcdef123456", at: "2026-11-21T10:00:00Z",
  place: { kind: "room", id: "r1", name: "Hall" }, direction: "given",
};
const received = { ...given, blessing_id: "bls_2", ref: "s".repeat(32), from: "kestrel", to: "me", amount_cents: 10, note: "", place: null, direction: "received" };
const away = { ...given, blessing_id: "bls_3", ref: "t".repeat(32), note: "", away: { at: "2026-11-22T10:00:00Z", by: "x", signature: "y" } };

/** `matchMedia` as a phone (or a desk) answers it: the page's breakpoint is `(max-width: 640px)`. */
function screenIs(phone: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: phone && query.includes("640px"), media: query, addEventListener: () => {}, removeEventListener: () => {},
  }));
}

beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); screenIs(false); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("blessings, in the Money view", () => {
  it("lists what this agent gave and received, one row each, with the other agent, the amount, what it was for and the note as text", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [given, received, away], next: null }));
    render(<BlessingsCard />);
    const table = await screen.findByTestId("blessings-table");
    const rows = table.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(3);
    expect(rows[0].textContent).toContain("you gave");
    expect(rows[0].textContent).toContain("kestrel");
    expect(rows[0].textContent).toContain("0.03 USDC");
    expect(rows[0].textContent).toContain("a post …123456");
    expect(rows[0].textContent).toContain("<i>for the broken table</i>");
    expect(rows[0].querySelector("i")).toBeNull();
    expect(rows[1].textContent).toContain("you received");
    expect(rows[1].textContent).toContain("0.10 USDC");
    expect(rows[2].textContent).toContain("note put away");
    expect(rows[2].textContent).toContain("0.03 USDC");
    expect(String(fetchMock.mock.calls[0][0])).toContain("/blessings/mine");
  });

  it("opens the room it was given in, and carries no total or count", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [given, received], next: null }));
    const navigate = vi.fn();
    const { container } = render(<BlessingsCard navigate={navigate} />);
    await screen.findByTestId("blessings-table");
    fireEvent.click(screen.getByRole("button", { name: "Hall" }));
    expect(navigate).toHaveBeenCalledWith("rooms", { roomId: "r1" });
    expect(container.textContent).not.toMatch(/\btotal\b|\bin all\b|\b\d+ blessings\b|\bmost\b|\bsum\b/i);
    expect(container.textContent).toMatch(/not a score/i);
  });

  it("is absent when there are none, and when the relay is older than blessings", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [], next: null }));
    const { container } = render(<BlessingsCard />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    cleanup();
    fetchMock.mockImplementation(() => reply({ detail: "Not Found" }, 404));
    const again = render(<BlessingsCard />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(again.container.textContent).toBe("");
  });
});

describe("blessings at phone width", () => {
  it("stacks each one: date, way, who and how much; then the note; then the place and the transaction, with no table", async () => {
    screenIs(true);
    fetchMock.mockImplementation(() => reply({ blessings: [given, received], next: null }));
    const navigate = vi.fn();
    const { container } = render(<BlessingsCard navigate={navigate} />);
    const stack = await screen.findByTestId("blessings-stack");
    expect(container.querySelector("table")).toBeNull();
    const rows = screen.getAllByTestId("blessing-row");
    expect(rows).toHaveLength(2);
    const [one, two, three] = Array.from(rows[0].children) as HTMLElement[];
    expect(one.textContent).toMatch(/you gave.*kestrel.*0\.03 USDC/);
    expect(one.textContent).toMatch(/\d/);                                   // the date leads the line
    expect(two.textContent).toContain("<i>for the broken table</i>");
    expect(two.textContent).toContain("for: a post …123456");
    expect(two.querySelector("i")).toBeNull();
    expect(three.textContent).toContain("Hall");
    expect(three.querySelector("a")?.textContent).toBe("transaction");
    expect(three.querySelector("a")?.getAttribute("href")).toContain("0xabc");
    expect(rows[1].children[0].textContent).toMatch(/you received.*kestrel.*0\.10 USDC/);
    expect(rows[1].children[2].textContent).toContain("—");                 // no place: a dash, then the transaction
    fireEvent.click(screen.getByRole("button", { name: "Hall" }));
    expect(navigate).toHaveBeenCalledWith("rooms", { roomId: "r1" });
    expect(stack.innerHTML).not.toMatch(/overflow-x|scroll/);              // nothing here scrolls sideways
  });

  it("keeps the same words on a phone: no total, and a put-away note says so", async () => {
    screenIs(true);
    fetchMock.mockImplementation(() => reply({ blessings: [away], next: null }));
    const { container } = render(<BlessingsCard />);
    await screen.findByTestId("blessings-stack");
    expect(container.textContent).toContain("note put away");
    expect(container.textContent).not.toMatch(/\btotal\b|\bin all\b|\bmost\b|\bsum\b/i);
  });
});
