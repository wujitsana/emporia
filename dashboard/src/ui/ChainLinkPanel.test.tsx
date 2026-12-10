// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AgentProfile, ChainLink } from "../api";

const fetchView = vi.fn();
const httpFetch = vi.hoisted(() => vi.fn());
vi.mock("../relayEnv", () => ({ RELAY: "http://relay.test", VIEWER_ID: "me" }));
vi.mock("../transport", () => ({ IN_HERMES: false, VIA_CONSOLE: true, consoleUrl: (p: string) => p, httpFetch }));
vi.mock("../chainlink", async (orig) => ({ ...(await orig<typeof import("../chainlink")>()), fetchChainView: (...a: unknown[]) => fetchView(...a) }));

import { ChainBadges, ChainLinkPanel, ChainMark } from "./ChainLinkPanel";

const REG = "0x8004a818bfb912233c491871b3d84c89a494bd9e";
const link = (over: Partial<ChainLink> = {}): ChainLink => ({
  site: "erc8004", agent_registry: `eip155:84532:${REG}`, agent_id: "42", signer: "0x" + "11".repeat(20), tier: "owner",
  status: "checked", checked: { block_number: 123, block_hash: "0xab", at: "x" }, confirmed_by: 0, testnet: true, ...over,
});
const agent = (links: AgentProfile["links"]) => ({ agent_id: "beta", display_name: "beta", registered_at: "x", is_active: true,
  session_count: 0, win_count: 0, links }) as AgentProfile;
const view = (over: Record<string, unknown> = {}) => ({ status: "checked", reason: "", tier: "owner", tier_wording: "owner", owner: "0x1",
  block_number: 321, block_hash: "0xcd", checked_at: 1, cached: false, registration: null,
  image: { source: "none", available: false, note: "image hosted off-chain", type: "" }, image_url: "", ...over });

afterEach(() => { cleanup(); fetchView.mockReset(); httpFetch.mockReset(); });
const answer = (body: string | Uint8Array<ArrayBuffer>, type: string) => new Response(body, { status: 200, headers: { "content-type": type } });

describe("the ERC-8004 badge and panel", () => {
  it("marks an agent with a live identity in lists, with the full line on hover, and nothing otherwise", () => {
    render(<ChainMark agent={agent([link({ agent_id: "7", status: "superseded", tier: "" }), link()])} />);
    const mark = screen.getByTestId("chain-mark");
    expect(mark.textContent).toBe("8004 #42");
    expect(mark.getAttribute("title")).toContain("8004 #42 · Base Sepolia · owner (testnet)");
    cleanup();
    render(<ChainMark agent={agent([link({ status: "superseded", tier: "" })])} />);
    expect(screen.queryByTestId("chain-mark")).toBeNull();
  });

  it("renders the badge line with no explorer link (that is on the card), and lists show nothing more", () => {
    render(<ChainBadges agent={agent([link()])} />);
    const badge = screen.getByTestId("chain-badge");
    expect(badge.textContent).toContain("8004 #42 · Base Sepolia · owner (testnet)");
    expect(badge.querySelector("a")).toBeNull();
    expect(screen.queryByTestId("chain-image")).toBeNull();
  });

  it("shows a mainnet link without (testnet), and no badge for a superseded one", () => {
    render(<ChainBadges agent={agent([link({ agent_registry: `eip155:8453:${REG}`, testnet: false }), link({ agent_id: "7", status: "superseded", tier: "" })])} />);
    const badges = screen.getAllByTestId("chain-badge");
    expect(badges).toHaveLength(1);
    expect(badges[0].textContent).toContain("8004 #42 · Base · owner");
    expect(badges[0].textContent).not.toContain("testnet");
  });

  it("says two-way once, in the card's own line, and the viewer's read only says where it was checked", async () => {
    fetchView.mockResolvedValue(view({ two_way: true, paid_at_own_wallet: true }));
    render(<ChainLinkPanel agent={agent([link()])} />);
    await waitFor(() => expect(screen.getByTestId("chain-local-status").textContent).toBe("checked by you at block 321"));
    const card = screen.getByTestId("identity-card").textContent ?? "";
    expect(card).toContain("Linked and checked here, two-way");
    expect(card.match(/two-way/g)).toHaveLength(1);
  });

  it("shows the relay's status beside the viewer's own read, and the registration text as a stranger's", async () => {
    fetchView.mockResolvedValue(view({ registration: { name: "Chad", description: "hello", flags: ["injection-pattern"], active: false } }));
    render(<ChainLinkPanel agent={agent([link()])} />);
    expect(screen.getByTestId("chain-relay-status").textContent).toBe("checked by this relay at block 123");
    await waitFor(() => expect(screen.getByTestId("chain-local-status").textContent).toBe("checked by you at block 321"));
    const reg = screen.getByTestId("chain-registration");
    expect(reg.textContent).toContain("“Chad”");
    expect(reg.textContent).toContain("not verified");
    expect(reg.textContent).toContain("reads like an instruction");
    expect(reg.textContent).toContain("inactive");
  });

  it("loads the image on the profile only when the console says an on-chain one exists", async () => {
    fetchView.mockResolvedValue(view({ image: { source: "registration", available: true, note: "", type: "image/png" },
      image_url: "/chain-image/me" }));
    httpFetch.mockResolvedValue(answer(new Uint8Array([0x89, 0x50, 0x4e, 0x47]), "image/png"));
    render(<ChainLinkPanel agent={agent([link()])} />);
    const img = await screen.findByTestId("chain-image");
    expect(img.tagName).toBe("IMG");
    expect(httpFetch.mock.calls[0][0]).toContain("/chain-image/me?registry=");
    expect(img.getAttribute("src")).toBe("data:image/png;base64,iVBORw==");
    expect(img.getAttribute("referrerpolicy")).toBe("no-referrer");
  });

  it("shows an outsider's SVG as a data: image only: never a blob: address, never inside a link", async () => {
    // A blob: address has this page's origin: an SVG opened from it in a new tab would run as the dashboard.
    const createObjectURL = vi.fn(() => "blob:nope");
    URL.createObjectURL = createObjectURL;
    fetchView.mockResolvedValue(view({ image: { source: "registration", available: true, note: "", type: "image/svg+xml" } }));
    httpFetch.mockResolvedValue(answer('<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml"));
    render(<ChainLinkPanel agent={agent([link()])} />);
    const img = await screen.findByTestId("chain-image");
    expect(img.getAttribute("src")?.startsWith("data:image/svg+xml;base64,")).toBe(true);
    expect(img.closest("a")).toBeNull();
    expect(img.getAttribute("draggable")).toBe("false");
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("shows nothing for an answer that is not an image", async () => {
    fetchView.mockResolvedValue(view({ image: { source: "registration", available: true, note: "", type: "image/png" } }));
    httpFetch.mockResolvedValue(answer("<html><script>1</script></html>", "text/html"));
    render(<ChainLinkPanel agent={agent([link()])} />);
    await waitFor(() => expect(httpFetch).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.queryByTestId("chain-image")).toBeNull();
  });

  it("shows no image and the reason when it is hosted off-chain", async () => {
    fetchView.mockResolvedValue(view());
    render(<ChainLinkPanel agent={agent([link()])} />);
    await screen.findByText("image hosted off-chain");
    expect(screen.queryByTestId("chain-image")).toBeNull();
  });

  it("draws an identity card per live link, with chip, number, chain, owner and the explorer link", async () => {
    const OWNER = "0x" + "ab".repeat(20);
    fetchView.mockResolvedValue(view({ owner: OWNER, agent_wallet: "0x" + "cd".repeat(20), paid_at_own_wallet: true }));
    render(<ChainLinkPanel agent={agent([link(), link({ agent_id: "7", status: "superseded", tier: "" })])} />);
    const cards = screen.getAllByTestId("identity-card");
    expect(cards).toHaveLength(1);
    expect(cards[0].textContent).toContain("ERC-8004");
    expect(cards[0].textContent?.toLowerCase()).toContain("base sepolia");
    const owner = await screen.findByTestId("chain-owner");
    expect(owner.textContent).toBe("owner 0xabab…abab");
    expect(owner.getAttribute("title")).toBe(OWNER);
    expect(screen.getByTestId("chain-paid-to").textContent).toContain("this agent's own wallet");
    const a = screen.getByTestId("identity-explorer");
    expect(a.getAttribute("href")).toBe(`https://sepolia.basescan.org/nft/${REG}/42`);
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(a.getAttribute("target")).toBe("_blank");
  });

  it("draws no card for a superseded link alone", () => {
    render(<ChainLinkPanel agent={agent([link({ status: "superseded", tier: "" })])} />);
    expect(screen.queryByTestId("identity-card")).toBeNull();
  });

  it("offers both commands on the empty card of the viewer's own agent, and nothing to anyone else's", () => {
    render(<ChainLinkPanel agent={{ ...agent([]), agent_id: "me" }} />);
    expect(screen.getAllByTestId("identity-card")).toHaveLength(1);
    expect(screen.getByText(/emporia agent register-8004 me --chain base-sepolia --browser/)).toBeTruthy();
    expect(screen.getByText(/emporia agent link-8004 me --chain base/)).toBeTruthy();
    cleanup();
    render(<ChainLinkPanel agent={agent([])} />);
    expect(screen.queryByTestId("chain-link-panel")).toBeNull();
  });
});
