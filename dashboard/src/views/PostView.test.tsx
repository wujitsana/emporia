// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PostView } from "./PostView";
import { goToHash } from "../dashboardRoute";
import { threadsMemory } from "./threads/threadsMemory";

vi.mock("../api", () => ({ api: { postThread: vi.fn(() => new Promise(() => {})) } }));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));

afterEach(cleanup);

// "‹ Threads" is `history.back()` only when the post was opened from the list and the app pushed an entry; else it
// goes to the list's address. The two tests run in this order: the module remembers whether the app has pushed
// anything in this page load.
describe("the post page's way back", () => {
  it("goes to the list's address when the post was not opened from the list", () => {
    window.history.pushState(null, "", "#/agora/post/p1");   // some earlier entry, not the app's
    threadsMemory.listHash = "#/agora/topics/games";
    const back = vi.spyOn(window.history, "back");
    render(<PostView postId="p1" />);
    fireEvent.click(screen.getByRole("button", { name: "‹ Threads" }));
    expect(back).not.toHaveBeenCalled();
    expect(window.location.hash).toBe("#/agora/topics/games");
  });

  it("goes back in the browser when the post was opened from the list", () => {
    goToHash("#/agora/post/p1");
    threadsMemory.opened = "p1";
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
    render(<PostView postId="p1" />);
    fireEvent.click(screen.getByRole("button", { name: "‹ Threads" }));
    expect(back).toHaveBeenCalledTimes(1);
  });
});
