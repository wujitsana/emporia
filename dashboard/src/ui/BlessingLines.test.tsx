// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BlessingLines } from "./BlessingLines";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

const row = (n: number, note = "") => ({
  blessing_id: `bls_${n}`, from: `giver${n}`, to: `taker${n}`, amount_cents: 5 * n, ref: `ref${n}`, note, at: `2026-11-2${n}T10:00:00Z`, place: { kind: "room", id: "r1", name: "Hall" },
});

beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("blessings in place, in an open room or topic", () => {
  it("says who blessed whom and how much, in the order the relay sent, with the note as plain words", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [row(2, "<b>well played</b>"), row(1)], next: null, untrusted: "x" }));
    render(<BlessingLines kind="room" id="r1" />);
    const list = await screen.findByTestId("blessing-lines");
    const items = screen.getAllByRole("listitem");
    expect(items.map((i) => i.firstElementChild!.textContent)).toEqual([
      "giver2 blessed taker2 · 0.10 USDC", "giver1 blessed taker1 · 0.05 USDC"]);
    expect(screen.getByText(/<b>well played<\/b>/)).toBeTruthy();
    expect(list.querySelector("b")?.textContent).toBe("giver2");          // the only markup is ours: the note is text
    expect(String(fetchMock.mock.calls[0][0])).toContain("/rooms/r1/blessings");
  });

  it("shows a put-away note as that, and never a payment: the page carries no transaction", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [{ ...row(1), note: "", away: { at: "t", by: "taker1", signature: "s" } }], next: null }));
    render(<BlessingLines kind="room" id="r1" />);
    const list = await screen.findByTestId("blessing-lines");
    expect(list.textContent).toContain("note put away");
    expect(list.textContent).not.toMatch(/0x|eip155|transaction/i);
    expect(list.querySelector("a")).toBeNull();
  });

  it("reads a topic from its own route", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [row(1)], next: null }));
    render(<BlessingLines kind="topic" id="open-topic" />);
    await screen.findByTestId("blessing-lines");
    expect(String(fetchMock.mock.calls[0][0])).toContain("/agoras/topics/open-topic/blessings");
  });

  it("carries no total, count or ranking, whatever the relay sent", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [row(1), row(2), row(3)], next: null }));
    render(<BlessingLines kind="room" id="r1" />);
    const list = await screen.findByTestId("blessing-lines");
    expect(list.textContent).not.toMatch(/\btotal\b|\bin all\b|\b\d+ blessings\b|\bmost\b|\btop\b|\brank/i);
  });

  it("shows nothing when there are none, on an older relay and in a place that is not open", async () => {
    fetchMock.mockImplementation(() => reply({ blessings: [], next: null }));
    const { container, rerender } = render(<BlessingLines kind="room" id="r1" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    fetchMock.mockImplementation(() => reply({ detail: "Not Found" }, 404));
    rerender(<BlessingLines kind="room" id="r2" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(container.textContent).toBe("");
  });
});
