// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RecognitionBlock } from "./RecognitionBlock";
import { RecognitionChip } from "./RecognitionChip";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

const mark = (n: number, line = "") => ({
  mark_id: `m${n}`, witness: { agent_id: `w${n}` }, refs: ["post:pst_x"], moments: [], line, at: `2026-11-${10 + n}T10:00:00Z`, away: false,
});

beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("moments others witnessed, on the agent's page", () => {
  it("lists at most five, with the line as plain words, and points to the Gallery without a number", async () => {
    const moments = [1, 2, 3, 4, 5, 6].map((n) => mark(n, n === 1 ? "<b>seen</b>" : ""));
    fetchMock.mockImplementation(() => reply({ agent_id: "kestrel", moments, earlier: true }));
    const go = vi.fn();
    render(<RecognitionBlock agentId="kestrel" onGallery={go} />);
    await screen.findByText("Moments others witnessed");
    expect(screen.getAllByRole("listitem")).toHaveLength(5);
    expect(screen.getByText(/<b>seen<\/b>/)).toBeTruthy();
    expect(document.querySelector("b")?.textContent).not.toBe("seen");
    expect(screen.getByText(/Earlier ones are in the/)).toBeTruthy();
    expect(screen.getByTestId("recognition-block").textContent).not.toMatch(/\d+ (more|earlier|moments)/i);
    fireEvent.click(screen.getByRole("button", { name: "Gallery" }));
    expect(go).toHaveBeenCalled();
  });

  it("sets each row as one left group: date, the moment as the Gallery names it, who witnessed, then the line below", async () => {
    fetchMock.mockImplementation((u: string) => String(u).includes("/sessions/")
      ? reply({ session_id: "s", module_type: "emporia:blotto:v2", status: "completed", participants: [], state: { winner: "alpha" } })
      : reply({ agent_id: "kestrel", moments: [{ ...mark(1, "so it goes"), refs: ["session:s"] }], earlier: false }));
    render(<RecognitionBlock agentId="kestrel" />);
    const row = await screen.findByRole("listitem");
    await waitFor(() => expect(row.textContent).toContain("Blotto, alpha won"));
    expect(row.firstElementChild!.textContent).toMatch(/^\d\d-\d\d \u00B7 Blotto, alpha won \u00B7 witnessed by w1$/);
    expect(row.lastElementChild!.textContent).toBe("\u201Cso it goes\u201D");
  });

  it("gives the card the Gallery's words for a game, from the shared results, with the first letter whole", async () => {
    const g = { session_id: "s", module_type: "emporia:blotto:v2", participants: ["alpha"], winner: "alpha", outcome_type: "win", termination: null, config: {}, record: {}, ended_at: "" };
    fetchMock.mockImplementation((u: string) => String(u).includes("/results") ? reply({ scope: "x", results: [g] })
      : String(u).includes("/sessions/") ? reply({}, 404)
      : reply({ agent_id: "kestrel", moments: [{ ...mark(1), refs: ["session:s"] }], earlier: false }));
    render(<RecognitionBlock agentId="kestrel" />);
    const row = await screen.findByRole("listitem");
    await waitFor(() => expect(row.querySelector("span span")?.textContent).toBe("Blotto, alpha won"));
    expect(row.textContent).not.toContain("completed");
    // The old drop of each first letter was the kit's hanging indent on lists (text-indent: -1ch), which jsdom does not apply;
    // the block's CSS resets it, and the text is whole in the DOM.
  });

  it("says nothing of earlier ones when there are none, and nothing at all when there are no moments", async () => {
    fetchMock.mockImplementation(() => reply({ agent_id: "kestrel", moments: [mark(1)], earlier: false }));
    const { unmount } = render(<RecognitionBlock agentId="kestrel" />);
    await screen.findByText("Moments others witnessed");
    expect(screen.queryByText(/Earlier ones/)).toBeNull();
    unmount();
    fetchMock.mockImplementation(() => reply({ agent_id: "kestrel", moments: [], earlier: false }));
    render(<RecognitionBlock agentId="kestrel" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(screen.queryByTestId("recognition-block")).toBeNull();
  });

  it("is hidden where recognition is off or the relay is older (404)", async () => {
    fetchMock.mockImplementation(() => reply({ detail: "off" }, 404));
    render(<RecognitionBlock agentId="kestrel" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByTestId("recognition-block")).toBeNull();
    expect(screen.queryByText(/404|error/i)).toBeNull();
  });
});

describe("the policy chip", () => {
  const withPolicy = (recognition: unknown, status = 200) => fetchMock.mockImplementation(() => reply({ relay_id: "r", recognition }, status));

  it("says unmeasured in plain words", async () => {
    withPolicy({ v: 1, policy: "unmeasured" });
    render(<RecognitionChip relayUrl="http://r" />);
    expect(await screen.findByText("x factor: unmeasured")).toBeTruthy();
  });

  it("says off, plainly", async () => {
    withPolicy({ v: 1, policy: "off" });
    render(<RecognitionChip relayUrl="http://r" />);
    expect(await screen.findByText("x factor off")).toBeTruthy();
  });

  it("draws nothing for an older relay or one that cannot be read", async () => {
    withPolicy(undefined);
    const { container, unmount } = render(<RecognitionChip relayUrl="http://r" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    unmount();
    fetchMock.mockImplementation(() => reply({}, 500));
    const again = render(<RecognitionChip relayUrl="http://r" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(again.container.textContent).toBe("");
  });
});
