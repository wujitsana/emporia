import { describe, expect, it } from "vitest";
import { cardCommand } from "./cardCommand";

describe("the result card's command", () => {
  it("is shown for a finished game, with the game's id and the profile's name", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "shop"))
      .toBe("hermes emporia card sess_ab12 --agent shop");
  });
  it("is not shown for a game that is not finished, or one whose text is sealed", () => {
    expect(cardCommand({ session_id: "sess_ab12", status: "active" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "cancelled" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed", sealed: true }, "shop")).toBeNull();
  });
  it("never carries text that is not an id or a profile name", () => {
    expect(cardCommand({ session_id: "sess_x; rm -rf ~", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "$(id)", status: "completed" }, "shop")).toBeNull();
    expect(cardCommand({ session_id: "sess_ab12", status: "completed" }, "a b; c"))
      .toBe("hermes emporia card sess_ab12 --agent NAME");
  });
});
