// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { RoomMarks } from "./RoomMarks";

afterEach(cleanup);

describe("the signature mark says what was checked, and no more", () => {
  it("names the key the relay lists for the sender, and that it is not pinned here", () => {
    render(<RoomMarks verified sender="beta" note="opened here" />);
    const mark = screen.getByTestId("signed-mark");
    expect(mark.textContent).toBe("✓ signed · relay lists");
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

  it("names the key it checked against in its text", () => {
    render(<RoomMarks verified sender="beta" />);
    expect(screen.getByTestId("signed-mark").textContent).toBe("✓ signed · relay lists");
  });

  it("the relay's listing only, and says no checked log is read", () => {
    render(<RoomMarks verified sender="beta" />);
    expect(screen.getByTestId("signed-mark").getAttribute("title")).toContain("no key log your agent checked is read here");
  });

  it("says the key is in the viewing agent's checked log when it is", () => {
    render(<RoomMarks verified sender="beta" checkedBy="alpha" />);
    const mark = screen.getByTestId("signed-mark");
    expect(mark.textContent).toBe("✓ signed · checked log");
    const title = mark.getAttribute("title") ?? "";
    expect(title).toContain("in alpha's checked log");
    expect(title).toContain("pinned for beta");
    expect(title).not.toContain("no key log your agent checked is read here");
  });

  it("a failed check names the relay's listed key too", () => {
    const { container } = render(<RoomMarks verified={false} sender="beta" />);
    const warn = container.querySelector("span")!;
    expect(warn.textContent).toBe("✗ unverified");
    expect(warn.getAttribute("title")).toContain("the key this relay lists for beta");
  });
});
