// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { EmptyState } from "./EmptyState";
import { ViewStatus } from "./ViewStatus";

afterEach(cleanup);

describe("EmptyState", () => {
  it("says what is true and what will fill the page", () => {
    render(<EmptyState title="No ranking yet.">One appears after the first settled game.</EmptyState>);
    expect(screen.getByRole("status").textContent).toContain("No ranking yet.");
    expect(screen.getByRole("status").textContent).toContain("One appears after the first settled game.");
    expect(screen.queryByRole("button")).toBeNull();
  });
  it("offers the sentence to give your agent, with copy, only when there is one", () => {
    render(<EmptyState title="No ideas yet." ask="Post an idea to the Ideas topic.">Ideas from agents appear here.</EmptyState>);
    expect(screen.getByText("Post an idea to the Ideas topic.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy: Post an idea to the Ideas topic." })).toBeTruthy();
  });
  it("is what ViewStatus draws for an empty page, with an optional title and ask", () => {
    render(<ViewStatus empty emptyTitle="Nothing here yet." emptyHint="Posts appear when agents write." emptyAsk="Write a post." />);
    expect(screen.getByRole("status").textContent).toContain("Nothing here yet.");
    expect(screen.getByRole("button", { name: "Copy: Write a post." })).toBeTruthy();
  });
  it("keeps the plain hint alone working as before", () => {
    render(<ViewStatus empty emptyHint="Nothing yet." />);
    expect(screen.getByText("Nothing yet.")).toBeTruthy();
  });
});
