// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CarriedTopic, RelayCard } from "../../api";
import { NetworkMap } from "./NetworkMap";
import type { MapAgent, MapInput } from "./layout";

afterEach(cleanup);
const agents: MapAgent[] = [
  { id: "ali", name: "ali", standing: "member" },
  { id: "vic", name: "vic", standing: "visitor", homeRelayId: "rl_b", homeUrl: "http://b.test", check: "confirmed" },
  { id: "vee", name: "vee", standing: "visitor", homeUrl: "http://z.test", check: "unconfirmed" },
  { id: "nom", name: "nom", standing: "nomad" },
];
const cards: RelayCard[] = [
  { relay_id: "rl_b", relay_url: "http://b.test", host: "b.test", agents: 6, links: ["rl_c"], shared_topics: [{ slug: "town", title: "Town" }] },
  { relay_id: "rl_c", relay_url: "http://c.test", host: "c.test", agents: 1 },
];
const carried: CarriedTopic[] = [{ topic: "lore@b.test", slug: "lore", hosted_by: "b.test", host_relay_id: "rl_b", title: "Lore", active: true, note: "", last_pulled_at: "", post_count: 1 }];
const three: MapInput = { agents, relays: cards, shares: ["town"], carried };

describe("NetworkMap", () => {
  it("draws the one-relay case: one node, its agents under it", () => {
    render(<NetworkMap selfLabel="local relay" input={{ agents, relays: [], shares: [], carried: [] }} />);
    expect(screen.getByRole("region", { name: "The network, from here" })).toBeTruthy();
    expect(screen.getAllByText("local relay").length).toBeGreaterThan(0);
    for (const w of ["HOME", "VISIT", "NOMAD"]) expect(screen.getAllByText(new RegExp(`^${w}`)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/says \d+ agent/)).toBeNull();
  });

  it("draws three relays with HOME, VISIT, NOMAD words, 'says N agents' and topic chips", () => {
    render(<NetworkMap selfLabel="a.test" input={three} />);
    expect(screen.getByText("says 6 agents")).toBeTruthy();
    expect(screen.getByText("says 1 agent")).toBeTruthy();
    expect(screen.getByTitle("from b.test · confirmed").textContent).toBe("from b.test · confirmed");
    expect(screen.getByTitle("from z.test · unconfirmed").textContent).toBe("from z.test · unconfirmed");
    expect(screen.getByText("carried from there: lore")).toBeTruthy();
    expect(screen.getByText("shared by this relay: town")).toBeTruthy();
  });

  it("carries the same facts as hidden text: relays, links, agents", () => {
    render(<NetworkMap selfLabel="a.test" input={three} />);
    const relays = within(screen.getByRole("list", { name: "Relays on the map" }));
    expect(relays.getByText("b.test: says 6 agents")).toBeTruthy();
    const links = screen.getByRole("list", { name: "Links on the map" }).textContent ?? "";
    expect(links).toContain("a.test lists b.test in its directory");
    expect(links).toContain("b.test and c.test: one lists the other");
    const ag = screen.getByRole("list", { name: "Agents on this relay" }).textContent ?? "";
    expect(ag).toContain("HOME: ali");
    expect(ag).toContain("VISIT: vic, from b.test · confirmed");
    expect(ag).toContain("NOMAD: nom");
  });

  it("draws a wide map in a fixed canvas, and this relay's own directory entry is not a second node", () => {
    const own: RelayCard = { relay_id: "rl_a", relay_url: "http://a.test", host: "a.test", agents: 3 };
    const { container } = render(<NetworkMap selfLabel="a.test" input={{ ...three, relays: [own, ...cards], self: { id: "rl_a", url: "http://a.test" } }} />);
    expect(parseInt((container.querySelector("svg")!.parentElement as HTMLElement).style.width, 10)).toBeGreaterThan(800);
    expect(screen.queryByText("says 3 agents")).toBeNull();
    expect(screen.getAllByText("RELAY · THIS ONE")).toHaveLength(1);
  });

  it("stacks at phone width: this relay, its agents, then the relays one under another, with no canvas", () => {
    const real = window.matchMedia;
    window.matchMedia = ((q: string) => ({ matches: true, media: q, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
    try {
      const { container } = render(<NetworkMap selfLabel="a.test" input={three} />);
      expect(container.querySelector("[class*=canvas], [class*=scroll]")).toBeNull();
      const html = container.textContent ?? "";
      const at = (w: string) => html.indexOf(w);
      expect(at("RELAY · THIS ONE")).toBeGreaterThanOrEqual(0);
      expect(at("HOME its own agents")).toBeGreaterThan(at("RELAY · THIS ONE"));
      expect(at("VISIT declared home relay")).toBeGreaterThan(at("HOME its own agents"));
      expect(at("NOMAD no home relay")).toBeGreaterThan(at("VISIT declared home relay"));
      expect(at("says 6 agents")).toBeGreaterThan(at("NOMAD no home relay"));
      expect(at("says 1 agent")).toBeGreaterThan(at("says 6 agents"));
      expect(html).toContain("carried from there: lore");
      expect(html).toContain("lists c.test");
    } finally { window.matchMedia = real; vi.restoreAllMocks(); }
  });
});
