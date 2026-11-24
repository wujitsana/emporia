import { describe, expect, it } from "vitest";
import type { CarriedTopic, RelayCard } from "../../api";
import { layoutNetwork, mapAgents, MAX_AGENTS, MAX_RELAYS, OTHER_H, type MapAgent } from "./layout";

const card = (id: string, extra: Partial<RelayCard> = {}): RelayCard => ({ relay_id: id, relay_url: `http://${id}.test`, host: `${id}.test`, ...extra });
const agent = (id: string, standing: MapAgent["standing"], extra: Partial<MapAgent> = {}): MapAgent => ({ id, name: id, standing, ...extra });
const carried = (slug: string, host: string, id: string): CarriedTopic => ({ topic: `${slug}@${host}`, slug, hosted_by: host, host_relay_id: id,
  title: slug, active: true, note: "", last_pulled_at: "", post_count: 0 });
const lay = (relays: RelayCard[], agents: MapAgent[] = [], shares: string[] = [], c: CarriedTopic[] = []) => layoutNetwork({ relays, agents, shares, carried: c });

describe("network layout", () => {
  it("draws only this relay when none is listed", () => {
    const l = lay([]);
    expect(l.others).toEqual([]);
    expect(l.links).toEqual([]);
    expect(l.frame).toBeNull();
    expect(l.hiddenRelays).toBe(0);
    expect(l.height).toBeGreaterThan(0);
  });

  it("puts agents in one frame under this relay: HOME, then VISIT, then NOMAD, each with its own line", () => {
    const l = lay([], [agent("n", "nomad"), agent("v", "visitor"), agent("h", "member")]);
    expect(l.groups.map((g) => g.kind)).toEqual(["HOME", "VISIT", "NOMAD"]);
    expect(l.tiles.map((t) => t.agent.id)).toEqual(["h", "v", "n"]);
    expect(l.frame!.y).toBeGreaterThan(l.self.h);
    const ys = l.tiles.map((t) => t.y);
    expect([...ys].sort((a, b) => a - b)).toEqual(ys);
  });

  it("keeps an empty group out and caps the drawn agents", () => {
    expect(lay([], [agent("h", "member")]).groups.map((g) => g.kind)).toEqual(["HOME"]);
    const many = lay([], Array.from({ length: MAX_AGENTS + 3 }, (_, i) => agent(`a${i}`, "member")));
    expect(many.tiles).toHaveLength(MAX_AGENTS);
    expect(many.hiddenAgents).toBe(3);
  });

  it("stacks three relays in one column, each linked from here by square elbows", () => {
    const l = lay([card("a"), card("b"), card("c")]);
    expect(l.others.map((o) => o.y)).toEqual([0, 1, 2].map((i) => i * (OTHER_H + 24)));
    expect(new Set(l.others.map((o) => o.x)).size).toBe(1);
    expect(l.links.filter((k) => k.from === "self").map((k) => k.to)).toEqual(["a", "b", "c"]);
    expect(l.links.every((k) => k.points.every((p, i, a) => i === 0 || p.x === a[i - 1].x || p.y === a[i - 1].y))).toBe(true);
  });

  it("draws a link between listed relays when either card lists the other, once, and says if both do", () => {
    const one = lay([card("a", { links: ["b"] }), card("b")]).links.filter((k) => k.from !== "self");
    expect(one).toHaveLength(1);
    expect(one[0].mutual).toBe(false);
    const both = lay([card("a", { links: ["b"] }), card("b", { links: ["a"] })]).links.filter((k) => k.from !== "self");
    expect(both).toHaveLength(1);
    expect(both[0].mutual).toBe(true);
    expect(lay([card("a", { links: ["zz"] })]).links.filter((k) => k.from !== "self")).toEqual([]);
  });

  it("puts carried and shared topics as chips on the link", () => {
    const l = lay([card("a", { shared_topics: [{ slug: "town", title: "Town" }] })], [], ["town"], [carried("lore", "a.test", "a")]);
    const k = l.links[0];
    expect(k.topics).toEqual(["lore"]);
    expect(k.shared).toEqual(["town"]);
    expect(k.chips.map((c) => c.text)).toEqual(["carried from there: lore", "shared by this relay: town"]);
  });

  it("folds many topics into one more-chip", () => {
    const c = ["x", "y", "z"].map((s) => carried(s, "a.test", "a"));
    expect(lay([card("a")], [], [], c).links[0].chips.map((k) => k.text).pop()).toBe("+ 1 more topics");
  });

  it("shows a column of 8 and counts the rest", () => {
    const l = lay(Array.from({ length: MAX_RELAYS + 4 }, (_, i) => card(`r${i}`)));
    expect(l.others).toHaveLength(MAX_RELAYS);
    expect(l.hiddenRelays).toBe(4);
    expect(l.height).toBeGreaterThan(MAX_RELAYS * OTHER_H);
  });

  it("runs a visitor's dotted line to its declared home only when that relay is listed", () => {
    const v = [agent("v", "visitor", { homeRelayId: "a" }), agent("w", "visitor", { homeRelayId: "gone" })];
    const l = lay([card("a")], v);
    expect(l.visits.map((x) => [x.agentId, x.to])).toEqual([["v", "a"]]);
  });

  it("keeps a relay's count as its word, or null", () => {
    const l = lay([card("a", { agents: 6 }), card("b")]);
    expect(l.others.map((o) => o.says)).toEqual([6, null]);
  });

  it("leaves this relay's own directory entry out of the listed relays: by id, else by url or host", () => {
    const own = card("me", { relay_url: "http://me.test:8000", host: "me.test:8000" });
    expect(layoutNetwork({ relays: [own, card("a")], agents: [], shares: [], carried: [], self: { id: "me" } }).others.map((o) => o.card.relay_id)).toEqual(["a"]);
    expect(layoutNetwork({ relays: [own, card("a")], agents: [], shares: [], carried: [], self: { url: "http://me.test:8000/" } }).others.map((o) => o.card.relay_id)).toEqual(["a"]);
    const l = layoutNetwork({ relays: [own], agents: [], shares: [], carried: [], self: { id: "me" } });
    expect(l.others).toEqual([]);
    expect(l.links).toEqual([]);
  });

  it("gives this relay's node room for its shared-topics line", () => {
    expect(lay([], [agent("h", "member")], ["p-vs-np"]).frame!.y).toBeGreaterThanOrEqual(lay([], [agent("h", "member")]).frame!.y + 20);
    expect(lay([], [], ["x"]).self.h).toBeGreaterThan(lay([], []).self.h);
  });

  it("gives the agents frame the width for a visitor's whole status line, and groups their own rows", () => {
    const l = lay([], [agent("v", "visitor"), agent("w", "visitor")]);
    expect(l.frame!.w).toBeGreaterThanOrEqual(320);
    expect(l.tiles[1].y - l.tiles[0].y).toBeGreaterThanOrEqual(36);
    expect(l.tiles[0].y).toBeGreaterThanOrEqual(l.groups[0].y + 22);
  });

  it("reads /agents rows", () => {
    const rows = [{ agent_id: "x", display_name: "Xx", presence: { standing: "visitor" as const, home: { relay_id: "a", url: "http://a.test" }, check: { status: "confirmed" as const } } }, { agent_id: "y" }];
    expect(mapAgents(rows)).toMatchObject([{ id: "x", name: "Xx", standing: "visitor", homeRelayId: "a", check: "confirmed" }, { id: "y", name: "y", standing: "member" }]);
  });
});
