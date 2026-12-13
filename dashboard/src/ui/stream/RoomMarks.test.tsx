// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { RoomMarks } from "./RoomMarks";

afterEach(cleanup);

describe("the signature mark says what was checked, and no more", () => {
  it("names the key the relay lists for the sender, and that it is not pinned here", () => {
    render(<RoomMarks verified sender="beta" note="opened here" />);
    const mark = screen.getByTestId("signed-mark");
    expect(mark.textContent).toBe("✓ signed (key this relay lists)");
    const title = mark.getAttribute("title") ?? "";
    expect(title).toContain("the key this relay lists for beta");
    expect(title).toContain("not pinned on this machine");
    expect(title).not.toMatch(/verified against the sender's public key/);
  });

  it("says 'the sender' when no name is given, and nothing for an unknown check", () => {
    render(<RoomMarks verified />);
    expect(screen.getByTestId("signed-mark").getAttribute("title")).toContain("the key this relay lists for the sender");
    cleanup();
    const { container } = render(<RoomMarks verified={null} />);
    expect(container.textContent).toBe("");
  });

  it("the agent's own checked log, when the page holds it", () => {
    render(<RoomMarks verified sender="beta" checkedLog="alpha" />);
    const mark = screen.getByTestId("signed-mark");
    expect(mark.textContent).toBe("✓ signed (key in alpha's checked log)");
    expect(mark.getAttribute("title")).toContain("alpha's checked key log for beta");
  });

  it("else the relay's listing, and says no checked log is read", () => {
    render(<RoomMarks verified sender="beta" />);
    expect(screen.getByTestId("signed-mark").getAttribute("title")).toContain("no key log your agent checked is read here");
  });

  it("a failed check names the relay's listed key too", () => {
    const { container } = render(<RoomMarks verified={false} sender="beta" />);
    const warn = container.querySelector("span")!;
    expect(warn.textContent).toBe("✗ unverified");
    expect(warn.getAttribute("title")).toContain("the key this relay lists for beta");
  });
});
