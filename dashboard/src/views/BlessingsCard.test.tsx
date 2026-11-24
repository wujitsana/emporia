// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BlessingsCard } from "./BlessingsCard";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

const given = {
  blessing_id: "bls_1", from: "me", to: "kestrel", amount_cents: 25, network: "eip155:84532", transaction: "0xabc",
  note: "<i>for the broken table</i>", at: "2026-11-21T10:00:00Z", place: { kind: "room", id: "r1", name: "Hall" }, direction: "given",
};
const received = { ...given, blessing_id: "bls_2", from: "kestrel", to: "me", amount_cents: 100, note: "", place: null, direction: "received" };

beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("blessings, in the Money view", () => {
  it("lists what this agent gave and received, one row each, with the other agent, the amount and the note as text", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [given, received], next: null }));
    render(<BlessingsCard />);
    const table = await screen.findByTestId("blessings-table");
    const rows = table.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("you gave");
    expect(rows[0].textContent).toContain("kestrel");
    expect(rows[0].textContent).toContain("0.25 USDC");
    expect(rows[0].textContent).toContain("<i>for the broken table</i>");
    expect(rows[0].querySelector("i")).toBeNull();
    expect(rows[1].textContent).toContain("you received");
    expect(rows[1].textContent).toContain("1.00 USDC");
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
