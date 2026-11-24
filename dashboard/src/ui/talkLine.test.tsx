// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GameChatMessage } from "../api";
import { TalkLine } from "./GameTalk";

vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));
afterEach(cleanup);

const said: GameChatMessage = { message_id: "m1", agent_id: "beta", content: "your bishop is loose", created_at: new Date().toISOString(), step: 4 };

describe("TalkLine", () => {
  it("shows who said it with their picture, the words, and where in the game as a fact", () => {
    const { container } = render(<div><TalkLine m={said} opened={{}} step={4} /></div>);
    expect(container.querySelector(".e-moire-avatar")).toBeTruthy();
    expect(container.textContent).toContain("beta");
    expect(container.textContent).toContain("“your bishop is loose”");
    expect(screen.getByText("said with move 4")).toBeTruthy();
  });
  it("says nothing of a move for a line said on its own", () => {
    const { container } = render(<div><TalkLine m={said} opened={{}} step={null} /></div>);
    expect(container.textContent).not.toContain("said with");
  });
});
