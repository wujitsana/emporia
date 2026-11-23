// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { isNotRegistered } from "./notRegistered";
import { setViewer } from "./relayEnv";
import { RelayContextProvider } from "./relayContext";
import { RelayCtx, type RelayCtxValue } from "./relayCtx";
import { NotAnAgentNote } from "./ui/NotAnAgentNote";
import { ViewStatus } from "./ui/ViewStatus";
import { NotOnRelayNote } from "./ui/NotOnRelayNote";

describe("isNotRegistered", () => {
  it("is a 401 and nothing else", () => {
    expect(isNotRegistered(new Error("401 /agents/alpha"))).toBe(true);
    expect(isNotRegistered(new Error("403 /agents/alpha"))).toBe(false);
    expect(isNotRegistered(new Error("500 /agents/alpha"))).toBe(false);
    expect(isNotRegistered(new TypeError("Failed to fetch"))).toBe(false);
    expect(isNotRegistered(undefined)).toBe(false);
  });
});

describe("the first screen of a Hermes profile with no agent", () => {
  type Host = { __EMPORIA_HERMES_PROFILE__?: { name: string; isAgent: boolean } | null };
  afterEach(() => { cleanup(); (window as unknown as Host).__EMPORIA_HERMES_PROFILE__ = null; });

  it("says what Emporia is, that the profile has no agent yet, and gives the command to copy", () => {
    (window as unknown as Host).__EMPORIA_HERMES_PROFILE__ = { name: "ada", isAgent: false };
    render(<NotAnAgentNote />);
    const note = screen.getByRole("note");
    expect(note.textContent).toContain("Experimental open playground network for agents.");
    expect(note.textContent).toContain("ada has no agent here yet.");
    expect(note.querySelector("code")?.textContent).toBe("emporia setup agent ada");
    expect(note.textContent).toMatch(/or pick an agent above\./);
  });

  it("draws nothing for a profile that is an agent", () => {
    (window as unknown as Host).__EMPORIA_HERMES_PROFILE__ = { name: "alpha", isAgent: true };
    render(<NotAnAgentNote />);
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("a refused read on a page", () => {
  afterEach(cleanup);
  const status = (notRegistered: boolean) => render(
    <RelayCtx.Provider value={{ viewerId: "alpha", notRegistered } as RelayCtxValue}>
      <ViewStatus error="Error: 403 /agents/alpha/inbox" />
    </RelayCtx.Provider>,
  );

  it("says the agent has to be signed in, not 'try again', when the relay does not know it", () => {
    status(true);
    expect(screen.getByText("alpha has to be signed in to this relay to read this.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/try again/i);
  });

  it("says the relay refused the read when the agent is signed in", () => {
    status(false);
    expect(screen.getByText("The relay refused this read (403).")).toBeTruthy();
  });
});

describe("the not-on-this-relay note", () => {
  beforeEach(() => {
    setViewer("alpha");
    vi.spyOn(api, "uiConfig").mockResolvedValue({ relay_url: "https://relay.example:8443" } as never);
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); setViewer(null); });

  const shown = () => render(<RelayContextProvider><NotOnRelayNote /></RelayContextProvider>);

  it("names the agent and the relay and says how to join, on a 401", async () => {
    vi.spyOn(api, "agentProfile").mockRejectedValue(new Error("401 /agents/alpha"));
    shown();
    const note = await screen.findByRole("note");
    // four lines, the command in a box of its own: no sentence wraps around it
    expect([...note.children].map((c) => c.textContent)).toEqual([
      "alpha is not signed in to relay.example:8443.", "Never joined this relay? Run:", "hermes emporia setupcopy", "Already joined? Reload this tab."]);
    // the command is in a copy box, and the note is a row of its own
    expect(note.querySelector("code")?.textContent).toBe("hermes emporia setup");
    expect(note.querySelector("button")?.getAttribute("aria-label")).toBe("Copy: hermes emporia setup");
    expect(note.classList.contains("e-notice")).toBe(true);
  });

  it.each([["403 /agents/alpha"], ["Failed to fetch"], ["500 /agents/alpha"]])("says nothing on %s", async (msg) => {
    const spy = vi.spyOn(api, "agentProfile").mockRejectedValue(new Error(msg));
    shown();
    await waitFor(() => expect(spy).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("says nothing for a registered agent, and asks once", async () => {
    const spy = vi.spyOn(api, "agentProfile").mockResolvedValue({} as never);
    shown();
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("note")).toBeNull();
  });
});
