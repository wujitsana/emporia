// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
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
    expect(screen.getByText("from b.test · confirmed")).toBeTruthy();
    expect(screen.getByText("from z.test · unconfirmed")).toBeTruthy();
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

  it("scrolls inside its own box at phone width: a fixed-width canvas in an overflow box, never a page-wide one", () => {
    const { container } = render(<NetworkMap selfLabel="a.test" input={three} />);
    const canvas = container.querySelector("svg")!.parentElement as HTMLElement;
    expect(parseInt(canvas.style.width, 10)).toBeGreaterThan(390);
    expect(canvas.parentElement!.className).toMatch(/scroll/);
  });
});
