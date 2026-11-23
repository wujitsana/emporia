import { describe, expect, it } from "vitest";
import { selectWidth } from "./selectWidth";
import { pickerOptions } from "./pickerOptions";

describe("the header's agent select options", () => {
  it("always name the agent being viewed, even when the relay lists nobody", () => {
    expect(pickerOptions([], "ada")).toEqual(["ada"]);
    expect(pickerOptions(["beta", "alpha"], "ada")).toEqual(["ada", "alpha", "beta"]);
    expect(pickerOptions(["beta", "alpha"], "alpha")).toEqual(["alpha", "beta"]);
    expect(pickerOptions([], null)).toEqual([]);
  });
});

describe("the header's agent select", () => {
  it("is as wide as the name it shows: 20 characters whole, then it stops growing (an ellipsis)", () => {
    expect(selectWidth("wujitsana")).toBe("12ch");
    expect(selectWidth("agent-name-twenty-ch")).toBe("23ch");
    expect(selectWidth("a-very-long-agent-name-that-goes-on")).toBe("23ch");
    expect(selectWidth("a")).toBe("9ch");
  });
});
