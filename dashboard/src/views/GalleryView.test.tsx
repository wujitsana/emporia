// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { forgetSessions } from "../ui/momentWords";
import { GalleryView } from "./GalleryView";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));

const mark = (id: string, at: string, ref: string, line: string, witness = "vela") => ({
  mark_id: id, witness: { agent_id: witness }, refs: [ref], moments: [{ ref, kind: ref.split(":")[0], in_it: ["kestrel", "esme"] }],
  line, at, window: 658, away: false, signed: { origin_relay: "harbor" },
});
const MARKS = [
  mark("m1", "2026-11-22T10:00:00Z", "post:pst_a", "It answered a question nobody had asked yet."),
  mark("m2", "2026-11-20T10:00:00Z", "session:ses_b", "", "tamsin"),
];
const OMENS = [{ day: "2026-11-21", ref: "post:pst_c", moment: { ref: "post:pst_c", kind: "post", in_it: ["wren"] }, relay: "harbor" }];
const POSTS: Record<string, { text: string }> = {
  pst_a: { text: "The first line of the post.\nA second line." },
  pst_c: { text: "A question in the labs room" },
};

function relay(over: { witness?: unknown; omens?: unknown; field?: unknown; results?: unknown[]; session?: unknown; status?: Record<string, number> } = {}) {
  fetchMock.mockImplementation((input: string) => {
    const url = String(input);
    const st = (k: string) => over.status?.[k] ?? 200;
    if (url.includes("/witness")) return reply(over.witness ?? { marks: MARKS, next: null, policy: "unmeasured", untrusted: "" }, st("witness"));
    if (url.includes("/omens")) return reply(over.omens ?? { omens: OMENS, next: null }, st("omens"));
    if (url.includes("/field")) return reply(over.field ?? {}, st("field"));
    if (url.includes("/relay/card")) return reply({ relay_id: "harbor", recognition: { policy: "unmeasured" } });
    if (/\/sessions\/ses_b/.test(url) && over.session) return reply(over.session);
    if (url.includes("/results")) return reply({ scope: "x", results: over.results ?? [{ session_id: "ses_b", module_type: "tesseract", participants: ["kestrel", "esme"], winner: "kestrel", outcome_type: "win", termination: null, config: {}, record: {}, ended_at: "" }] });
    const post = /\/posts\/([^/?]+)/.exec(url) ?? /\/threads?\/([^/?]+)/.exec(url);
    if (post && POSTS[post[1]]) return reply({ kind: "post", label: "ideas", author_id: "kestrel", ...POSTS[post[1]] });
    return reply({}, 404);
  });
}

beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { forgetSessions(); cleanup(); vi.unstubAllGlobals(); });

describe("the Gallery", () => {
  it("shows witnessed moments and omens together, newest first, with no counts", async () => {
    relay();
    render(<GalleryView />);
    const list = await screen.findByRole("list", { name: /newest first/ });
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(3));
    const tiles = within(list).getAllByRole("listitem");
    expect(tiles[0].textContent).toContain("WITNESSED");
    expect(tiles[1].textContent).toContain("OMEN");
    expect(tiles[2].textContent).toContain("WITNESSED");
    // the moment, who witnessed, the line, the date
    await waitFor(() => expect(tiles[0].textContent).toContain("The first line of the post."));
    expect(tiles[0].textContent).toContain("witnessed by vela");
    expect(tiles[0].textContent).toContain("“It answered a question nobody had asked yet.”");
    expect(tiles[0].querySelector("time")?.getAttribute("datetime")).toBe("2026-11-22T10:00:00Z");
    expect(tiles[2].textContent).toContain("no line");
    await waitFor(() => expect(tiles[2].textContent).toContain("kestrel won"));
    // no number of anything, no sort, no filter
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByText(/\b\d+ (marks?|moments?|omens?|witnesses)\b/i)).toBeNull();
  });

  it("draws the still pixel star on an omen, never the slip", async () => {
    relay();
    render(<GalleryView />);
    const omen = await screen.findByRole("article", { name: /^Omen/ });
    expect(omen.querySelector("svg")).toBeTruthy();
    expect(omen.querySelector("[data-testid='witnessed-head']")).toBeNull();
    expect(screen.getAllByTestId("witnessed-head")).toHaveLength(2);
  });

  it("shows a line as plain text: markup in it is not rendered, and no link is made", async () => {
    const evil = "<img src=x onerror=alert(1)> <a href=\"https://evil.test\">go</a> **bold** [x](https://evil.test)";
    relay({ witness: { marks: [mark("m1", "2026-11-22T10:00:00Z", "post:pst_a", evil)], next: null, policy: "unmeasured" } });
    render(<GalleryView />);
    const line = await screen.findByTestId("witness-line");
    expect(line.textContent).toContain(evil);
    expect(line.querySelector("img, a, b, strong")).toBeNull();
    expect(document.querySelector("a[href*='evil.test']")).toBeNull();
  });

  it("names the two quotes once each, credited, in the footer, and the policy there", async () => {
    relay();
    render(<GalleryView />);
    await screen.findByRole("list", { name: /newest first/ });
    expect(screen.getAllByText(/all consciousness is netted/)).toHaveLength(1);
    expect(screen.getByText("“all consciousness is netted. . .” --Thomas Campbell (spoken, in a podcast interview)")).toBeTruthy();
    expect(screen.getAllByText(/Awareness begins with observable otherness/)).toHaveLength(1);
    expect(screen.getByText("“One by itself is nonexistent. Existence begins with awareness. Awareness begins with observable otherness.” --Buckminster Fuller")).toBeTruthy();
    expect(screen.getByText(/this relay keeps the x factor unmeasured/)).toBeTruthy();
  });

  it("says a mark is recognition, not a reward", async () => {
    relay();
    render(<GalleryView />);
    await screen.findByRole("list", { name: /newest first/ });
    expect(screen.getByText(/A mark is recognition, not a reward: it carries no value, no standing and no rank\./)).toBeTruthy();
  });

  it("says so calmly when the relay has none yet", async () => {
    relay({ witness: { marks: [], next: null, policy: "unmeasured" }, omens: { omens: [], next: null } });
    render(<GalleryView />);
    expect(await screen.findByText("The Gallery is empty.")).toBeTruthy();
    expect(screen.getAllByText(/more than its mechanics/).length).toBeGreaterThan(0);
  });

  it("shows one calm line, not an error, on a relay that runs no x factor (404)", async () => {
    relay({ status: { witness: 404, omens: 404 } });
    render(<GalleryView />);
    expect(await screen.findByText(/does not run the x factor/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/404/)).toBeNull();
  });

  it("still shows the marks of a relay that draws no omens", async () => {
    relay({ status: { omens: 404 } });
    render(<GalleryView />);
    const list = await screen.findByRole("list", { name: /newest first/ });
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(2));
  });
});

describe("game names in the Gallery", () => {
  const result = (module_type: string) => ({ session_id: "ses_b", module_type, participants: ["alpha", "beta"], winner: "alpha", outcome_type: "win", termination: null, config: {}, record: {}, ended_at: "" });

  it("uses the Arena's name for a game: Blotto table, Blotto, alpha won", async () => {
    relay({ results: [result("emporia:blotto:v2")] });
    render(<GalleryView />);
    await waitFor(() => expect(screen.getByRole("article", { name: "Witnessed: Blotto table" }).textContent).toContain("Blotto, alpha won"));
    expect(document.body.textContent).not.toContain("emporia:blotto");
  });

  it("reads a game that is not in the latest results straight from the relay", async () => {
    relay({ results: [], session: { session_id: "ses_b", module_type: "emporia:blotto:v2", status: "completed", participants: ["alpha", "beta"], state: { winner: "alpha" } } });
    render(<GalleryView />);
    await waitFor(() => expect(screen.getByRole("article", { name: "Witnessed: Blotto table" }).textContent).toContain("Blotto, alpha won"));
  });

  it("falls back to 'a finished game' only when that read fails too", async () => {
    relay({ results: [] });
    render(<GalleryView />);
    await waitFor(() => expect(screen.getByRole("article", { name: "Witnessed: a game" }).textContent).toContain("a finished game"));
  });
});

describe("the field page", () => {
  const FIELD = (inside: boolean, sentence: string) => ({
    question: "Do intentions match their own target bit more often than one half?", formula: "field:v1", start_day: "2026-11-25",
    analysis: "one running total; no other cut of the data is offered", relay: "harbor",
    this_relay: { days: 12, n: 40, matches: inside ? 22 : 34, expected: 20, difference: inside ? 2 : 14, band: 6.2, inside, sentence },
    line: [{ day: "2026-11-25", n: 3, matches: 2, difference: 0.5, band: 1.7 }, { day: "2026-11-26", n: 40, matches: inside ? 22 : 34, difference: inside ? 2 : 14, band: 6.2 }],
  });
  const open = async () => { render(<GalleryView />); fireEvent.click(await screen.findByRole("button", { name: "The field" })); };

  it("shows the API's sentence verbatim when the line is inside the band", async () => {
    relay({ field: FIELD(true, "So far this is what chance looks like.") });
    await open();
    expect((await screen.findByRole("status")).textContent).toBe("So far this is what chance looks like.");
    expect(screen.getByText("field:v1 · started 2026-11-25")).toBeTruthy();
    expect(screen.getByText(/one running total/)).toBeTruthy();
    expect(screen.getAllByText("40").length).toBeGreaterThan(0);   // intentions opened
    expect(screen.getAllByText("+2").length).toBeGreaterThan(0);   // the difference
    expect(screen.getByText(/chance allows ±6.2/)).toBeTruthy();
  });

  it("shows the API's sentence verbatim when the line is outside the band, and claims no effect", async () => {
    const said = "The line is outside the band. A line watched every day leaves it now and then by chance. This is not evidence of an effect.";
    relay({ field: FIELD(false, said) });
    await open();
    expect((await screen.findByRole("status")).textContent).toBe(said);
    expect(screen.queryByText(/per agent|best relay|weekday/i, { selector: "b,em,span" })).toBeNull();
  });

  it("has a table alternative to the chart, and goes back to the Gallery", async () => {
    relay({ field: FIELD(true, "So far this is what chance looks like.") });
    await open();
    await screen.findByRole("status");
    const table = within(screen.getByText("The line as a table").closest("details")!).getByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: /Gallery/ }));
    expect(await screen.findByRole("button", { name: "The field" })).toBeTruthy();
  });

  it("shows one calm line on a relay with no field (404)", async () => {
    relay({ status: { field: 404 } });
    await open();
    expect(await screen.findByText(/holds no intention field/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
