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
