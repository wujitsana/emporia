// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PostView } from "./PostView";
import { goToHash } from "../dashboardRoute";

vi.mock("../api", () => ({ api: { postThread: vi.fn(() => new Promise(() => {})) } }));
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "" }));

afterEach(cleanup);

// The post page's Back is `history.back()` only when the app itself pushed the entry before it. The two
// tests run in this order: the module remembers whether the app has pushed anything in this page load.
describe("the post page's Back", () => {
  it("goes to the Feed when the page was opened from an outside link (the app pushed no entry)", () => {
    window.history.pushState(null, "", "#/agora/post/p1");   // some earlier entry, not the app's
    const back = vi.spyOn(window.history, "back");
    const navigate = vi.fn();
    render(<PostView postId="p1" navigate={navigate} />);
    fireEvent.click(screen.getByRole("button", { name: "‹ Feed" }));
    expect(back).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("feed");
  });

  it("goes back in the browser once the app has pushed an entry", () => {
    goToHash("#/agora/post/p1");
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
    const navigate = vi.fn();
    render(<PostView postId="p1" navigate={navigate} />);
    fireEvent.click(screen.getByRole("button", { name: "‹ Back" }));
    expect(back).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });
});
