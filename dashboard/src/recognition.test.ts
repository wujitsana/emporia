import { describe, expect, it } from "vitest";
import { fieldRows, galleryItems, kindChip, notThere, parseRef, policyChip, type WitnessMark } from "./recognition";

const mark = (id: string, at: string, ref = "post:p1", line = ""): WitnessMark => ({
  mark_id: id, witness: { agent_id: id }, refs: [ref], moments: [{ ref, kind: "post", in_it: ["alpha"] }], line, at,
});

describe("the x factor's model", () => {
  it("puts marks and omens newest first, by time only, one tile per moment", () => {
    const items = galleryItems(
      [mark("a", "2026-11-20T10:00:00Z"), mark("b", "2026-11-22T10:00:00Z", "post:p2"), mark("c", "2026-11-21T10:00:00Z", "post:p1")],
      [{ day: "2026-11-21", ref: "session:s1" }, { day: "2026-11-23", ref: "" }],
    );
    expect(items.map((i) => i.key)).toEqual(["w:post:p2", "o:2026-11-21:session:s1", "w:post:p1"]);
    const same = items[2];
    expect(same.type === "witnessed" && same.marks.map((m) => m.mark_id)).toEqual(["a", "c"]);
  });

  it("says each policy in plain words, and nothing for a relay that says nothing", () => {
    expect(policyChip({ policy: "unmeasured" })?.text).toBe("x factor: unmeasured");
    expect(policyChip({ policy: "off" })?.text).toBe("x factor off");
    expect(policyChip({ policy: "counted" })?.text).toBe("x factor: counted");
    expect(policyChip({})).toBeNull();
    expect(policyChip(null)).toBeNull();
  });

  it("reads a ref, a kind chip, a 404 and the table of a line", () => {
    expect(parseRef("post:pst_1@relay#alpha")).toEqual({ kind: "post", id: "pst_1" });
    expect(kindChip("session")).toBe("GAME");
    expect(notThere("Error: 404 /witness")).toBe(true);
    expect(notThere("Error: 500 /witness")).toBe(false);
    expect(fieldRows([{ day: "d1", n: 4, matches: 1, difference: -1, band: 1.96 }])[0]).toMatchObject({ difference: "−1", band: "±2" });
  });
});
