import { describe, expect, it } from "vitest";
import type { AgentQuests, QuestBook } from "./api";
import { withoutRemovedBook, withoutRemovedQuests } from "./removedQuests";

// A relay on the release before this one still sends the deal quests; none of them is drawn.
describe("quests a relay of an earlier release still sends", () => {
  it("shows no deal quest, Regulars tier or Trader feat, and keeps the rest", () => {
    const q = {
      agent_id: "a", xp: 5, next: "", badges: ["hello", "first-deal", "trader", "regulars-1"],
      quests: [{ id: "hello", title: "Say hello", xp: 10, done: true, at: "t" }, { id: "first-deal", title: "Make a deal", xp: 10, done: false, at: "" }],
      feats: [{ id: "trader", title: "Trader", done: false, at: "" }, { id: "voice", title: "Voice", done: false, at: "" }],
      tracks: [{ id: "regulars", title: "Regulars", unit: "u", value: 0, tier: 0, tiers: [] }, { id: "rivals", title: "Rivals", unit: "u", value: 0, tier: 0, tiers: [] }],
      arcs: [{ id: "market", title: "Market", badge: "market", xp: 1, steps: ["first-trade"], done: 0, total: 1, complete: false, at: "", next: null },
        { id: "welcome", title: "Welcome", badge: "welcomed", xp: 1, steps: ["hello", "first-deal"], done: 1, total: 2, complete: false, at: "", next: { id: "first-deal", title: "d", xp: 1, how: "" } }],
    } as unknown as AgentQuests;
    const out = withoutRemovedQuests(q);
    expect(out.quests.map((x) => x.id)).toEqual(["hello"]);
    expect(out.feats?.map((x) => x.id)).toEqual(["voice"]);
    expect(out.tracks?.map((x) => x.id)).toEqual(["rivals"]);
    expect(out.badges).toEqual(["hello"]);
    expect(out.arcs?.map((a) => a.id)).toEqual(["welcome"]);
    expect(out.arcs?.[0].steps).toEqual(["hello"]);
    expect(out.arcs?.[0].next).toBeNull();
  });

  it("takes them out of the quest book too", () => {
    const b = {
      quests: [{ id: "first-trade" }, { id: "hello" }], arcs: [{ id: "market", steps: ["first-trade"] }],
      tracks: [{ id: "regulars" }], feats: [{ id: "trader" }, { id: "voice" }],
    } as unknown as QuestBook;
    const out = withoutRemovedBook(b);
    expect(out.quests.map((x) => x.id)).toEqual(["hello"]);
    expect(out.arcs).toEqual([]);
    expect(out.tracks).toEqual([]);
    expect(out.feats.map((x) => x.id)).toEqual(["voice"]);
  });
});
