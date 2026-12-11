// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { VerifyBadge } from "./VerifyBadge";

// "unverified" is "partly checked": nothing was found wrong, some part rests on the relay. It must not wear the alarm
// look, and the reasons come from the console's /verify answer, not from text hardcoded here.

const transport = vi.hoisted(() => ({ via: true, report: {} as unknown }));
vi.mock("../transport", () => ({
  get VIA_CONSOLE() { return transport.via; },
  consoleUrl: (p: string) => p,
  httpFetch: vi.fn(async () => ({ ok: true, json: async () => transport.report })),
}));
vi.mock("../relayEnv", () => ({ VIEWER_ID: "viewer" }));

const base = { failures: 0, unchecked: 0, findings: [] as { check: string; status: string; detail: string }[] };

beforeEach(() => { transport.via = true; });
afterEach(() => cleanup());

describe("VerifyBadge", () => {
  it("says partly checked with the first reason and the count of the rest, in a neutral look", async () => {
    transport.report = { ...base, verdict: "unverified", unchecked: 2, reasons: ["the game ended on the clock; only the relay saw the time", "a second reason", "a third"] };
    const { container } = render(<VerifyBadge sessionId="s1" live={false} />);
    const label = await screen.findByText(/partly checked/);
    expect(label.textContent).toBe("◐ partly checked: the game ended on the clock; only the relay saw the time +2 more");
    expect(container.querySelector(".e-status-txt")).toBeNull();
    expect(container.querySelectorAll("li").length).toBe(3);
    expect(container.querySelector("details")?.getAttribute("title")).toContain("a second reason");
  });

  it("names a single reason with no count", async () => {
    transport.report = { ...base, verdict: "unverified", reasons: ["only one"] };
    render(<VerifyBadge sessionId="s2" live={false} />);
    expect((await screen.findByText(/partly checked/)).textContent).toBe("◐ partly checked: only one");
  });

  it("keeps verified and the problem alarm as they were", async () => {
    transport.report = { ...base, verdict: "ok" };
    const ok = render(<VerifyBadge sessionId="s3" live={false} />);
    expect(await screen.findByText("✓ verified here")).toBeTruthy();
    ok.unmount();
    transport.report = { ...base, verdict: "fail", failures: 2, findings: [{ check: "log_chain", status: "fail", detail: "x" }] };
    const bad = render(<VerifyBadge sessionId="s4" live={false} />);
    expect((await screen.findByText("✗ 2 problems")).className).toContain("e-status-txt");
    expect(bad.container.textContent).not.toContain("partly");
  });

  it("shows nothing where the relay serves the page (no console in front)", async () => {
    transport.via = false;
    transport.report = { ...base, verdict: "unverified", reasons: ["r"] };
    const { container } = render(<VerifyBadge sessionId="s5" live={false} />);
    await new Promise((r) => setTimeout(r, 20));
    expect(container.textContent).toBe("");
  });
});
