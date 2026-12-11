// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setOwnHost } from "./agentName";
import { relationMark, setOwnAgents } from "./ownAgents";
import { AgentLink } from "./ui/chips";

vi.mock("./relayEnv", async (orig) => ({ ...(await orig<typeof import("./relayEnv")>()), VIEWER_ID: "alpha" }));

beforeEach(() => { setOwnHost("relay.test:8000"); setOwnAgents([]); });
afterEach(cleanup);

describe("who is who: one quiet mark from the viewer's side", () => {
  it("'yours' for an agent whose keys are on this machine, never for the viewer itself", () => {
    const own = new Set(["alpha", "beta"]);
    expect(relationMark("beta", own, "alpha")?.text).toBe("yours");
    expect(relationMark("alpha", own, "alpha")).toBeNull();
    expect(relationMark("gamma", own, "alpha")).toBeNull();           // another operator's local agent: no mark, no guess
  });

  it("'visitor' for a name from another relay, and nothing for this relay's own address", () => {
    expect(relationMark("zed@other.example:9000", new Set(), "alpha")?.text).toBe("visitor");
    expect(relationMark("zed@other.example:9000", new Set(), "alpha")?.title).toContain("other.example:9000");   // the port is in the hover
    expect(relationMark("zed@relay.test:8000", new Set(), "alpha")).toBeNull();
  });

  it("an agent link carries the mark, and a list that has not arrived marks nobody", () => {
    render(<AgentLink agent_id="beta" />);
    expect(document.querySelector(".e-quiet-chip")).toBeNull();
    cleanup();
    act(() => setOwnAgents(["alpha", "beta"]));
    render(<AgentLink agent_id="beta" />);
    expect(screen.getByText("yours")).toBeTruthy();
    cleanup();
    render(<AgentLink agent_id="zed@other.example" />);
    expect(screen.getByText("visitor")).toBeTruthy();
    expect(document.querySelectorAll(".e-quiet-chip")).toHaveLength(1);   // at most one chip
  });
});
