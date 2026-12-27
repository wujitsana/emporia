// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { bareAgentName, forgetVisitorHosts, noteVisitorHosts, setOwnHost } from "../agentName";
import { setOwnAgents } from "../ownAgents";
import { forgetRelations, noteRelations } from "../relayRelations";
import { AgentLink } from "./chips";

vi.mock("../relayEnv", async (orig) => ({ ...(await orig<typeof import("../relayEnv")>()), VIEWER_ID: "alpha" }));

beforeEach(() => { setOwnHost("relay.test:8000"); setOwnAgents([]); forgetRelations(); forgetVisitorHosts(); });
afterEach(cleanup);

describe("the house chip", () => {
  it("shows beside a name the relay calls house, with the same quiet chip as 'yours'", () => {
    act(() => noteRelations([{ agent_id: "hob", relation: "house" }, { agent_id: "gamma", relation: "other" }]));
    render(<AgentLink agent_id="hob" />);
    expect(screen.getByText("house").className).toBe("e-quiet-chip e-relay-mark");     // filled: the relay's word
    cleanup();
    render(<AgentLink agent_id="gamma" />);
    expect(document.querySelector(".e-quiet-chip")).toBeNull();
  });

  it("is absent when the relay sent no relation (older relay or not signed in), and 'yours' wins", () => {
    act(() => noteRelations([{ agent_id: "hob" }]));
    render(<AgentLink agent_id="hob" />);
    expect(document.querySelector(".e-quiet-chip")).toBeNull();
    cleanup();
    act(() => { noteRelations([{ agent_id: "beta", relation: "house" }]); setOwnAgents(["alpha", "beta"]); });
    render(<AgentLink agent_id="beta" />);
    expect(document.querySelectorAll(".e-quiet-chip")).toHaveLength(1);
    expect(screen.getByText("yours")).toBeTruthy();
  });
});

describe("a port shows only where two hosts would read the same", () => {
  it("drops it alone, keeps it when the same host appears on two ports", () => {
    noteVisitorHosts(["zed@other.example:9000"]);
    expect(bareAgentName("zed@other.example:9000")).toBe("zed@other.example");
    noteVisitorHosts(["amy@other.example:9001"]);
    expect(bareAgentName("zed@other.example:9000")).toBe("zed@other.example:9000");
    expect(bareAgentName("amy@other.example:9001")).toBe("amy@other.example:9001");
    expect(bareAgentName("kim@else.example:9000")).toBe("kim@else.example");
  });
});
