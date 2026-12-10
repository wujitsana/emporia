import { describe, expect, it } from "vitest";
import {
  explorerTxUrl,
  railLabel,
  sessionStatusLabel,
  settlementHealth,
  settlementHealthTitle,
  usdcAtomicToUsd,
  acceptsLabel,
  formatMicros,
  settlementFeeMicros,
  settlementPayoutMicros,
} from "./paymentFormat";

describe("a draw's settlement", () => {
  it("reads as no payment, not as paid", () => {
    expect(settlementHealthTitle({ status: "ended", transfer_status: "no_payment" })).toMatch(/^No payment/);
  });
});

describe("settlementHealth", () => {
  it("a failed capture is a failure, even though the row says settled", () => {
    expect(settlementHealth({ status: "settled", transfer_status: "capture_failed" })).toBe("failed");
  });
  it("money that reached the payee directly is settled", () => {
    for (const t of ["direct", "escrow_captured"])
      expect(settlementHealth({ status: "settled", transfer_status: t })).toBe("settled");
  });
  it("owed but not paid out is pending", () => {
    expect(settlementHealth({ status: "settled", transfer_status: "pending" })).toBe("pending");
  });
  it("a refund is a refund", () => {
    expect(settlementHealth({ status: "refunded", transfer_status: "refunded" })).toBe("refunded");
  });
});

describe("labels", () => {
  it("names the rail", () => {
    expect(railLabel("x402", "escrow_captured")).toBe("x402 (held, then paid)");
    expect(railLabel("x402", "direct")).toBe("x402");
    expect(railLabel(undefined)).toBe("—");
  });
  it("no label a person reads holds the word escrow", () => {
    const rails = ["x402", "tempo", "stripe", "other", undefined];
    const states = ["escrow_captured", "direct", "pending", "capture_failed", "refunded", undefined];
    for (const r of rails)
      for (const t of states) expect(railLabel(r as string | undefined, t as string | undefined)).not.toMatch(/escrow/i);
  });
  it("links Base transactions only", () => {
    expect(explorerTxUrl("eip155:84532", "0xab")).toBe("https://sepolia.basescan.org/tx/0xab");
    expect(explorerTxUrl("eip155:1", "0xab")).toBeNull();
    expect(explorerTxUrl("eip155:8453", null)).toBeNull();
  });
  it("formats USDC", () => {
    expect(usdcAtomicToUsd("975000")).toBe("$0.975");
    expect(usdcAtomicToUsd("1000000")).toBe("$1.00");
  });
  it("spells out awaiting_funding", () => {
    expect(sessionStatusLabel("awaiting_funding")).toBe("awaiting funding");
  });
});

describe("settlement split (P129)", () => {
  const cents = { platform_fee_cents: 2, winner_payout_cents: 98 };
  it("a captured hold reads the contract's exact split, not the rounded cents", () => {
    const s = { ...cents, platform_fee_atomic: "25000", winner_payout_atomic: "975000" };
    expect(formatMicros(settlementFeeMicros(s))).toBe("$0.025");
    expect(formatMicros(settlementPayoutMicros(s))).toBe("$0.975");
  });
  it("every other rail keeps its cents", () => {
    expect(formatMicros(settlementFeeMicros({ ...cents, platform_fee_atomic: null }))).toBe("$0.02");
    expect(formatMicros(settlementPayoutMicros(cents))).toBe("$0.98");
  });
  it("totals summed in micro-dollars agree with the chain", () => {
    const rows = [
      { ...cents, platform_fee_atomic: "25000", winner_payout_atomic: "975000" },
      { ...cents, platform_fee_atomic: "25000", winner_payout_atomic: "975000" },
    ];
    expect(formatMicros(rows.reduce((n, r) => n + settlementFeeMicros(r), 0))).toBe("$0.05");
  });
});

describe("what pays for what (P153)", () => {
  const both = { x402_enabled: true };
  it("says before paying what is accepted", () => {
    expect(acceptsLabel("entry", both)).toBe("accepts USDC");
    expect(acceptsLabel("entry", {})).toBe("no payment rail on this relay");
    expect(acceptsLabel("entry", { ...both, tempo_network: "eip155:42431" }))
      .toBe("accepts USDC · Tempo (Tempo Moderato testnet)");
  });
  it("names the networks USDC is taken on (P160)", () => {
    const nets = { ...both, x402_networks: ["eip155:84532", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"] };
    expect(acceptsLabel("entry", nets)).toBe("accepts USDC (Base Sepolia testnet, Solana devnet)");
  });
});
