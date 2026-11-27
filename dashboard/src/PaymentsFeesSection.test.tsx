// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { Health } from "./api";
import { RelayHealthCtx } from "./healthCtx";
import { PaymentsFeesSection } from "./PaymentsFeesSection";

afterEach(cleanup);

const show = (cap: number) => render(
  <RelayHealthCtx.Provider value={{ fee_bps: 100, payment_rails: ["free", "x402"], max_total_spend_cents: cap } as unknown as Health}>
    <PaymentsFeesSection settlements={[]} />
  </RelayHealthCtx.Provider>);

describe("the Payments card's spend line", () => {
  it("never says an agent's spending is unlimited when the relay sets no cap of its own", () => {
    show(0);
    const line = screen.getByText(/spend cap per agent/);
    expect(line.textContent).toContain("The relay's own spend cap per agent: none");
    expect(line.textContent).toContain("each agent's wallet keeps its own limits");
    expect(document.body.textContent).not.toMatch(/unlimited/i);
  });

  it("names the relay's cap when it sets one", () => {
    show(5000);
    expect(screen.getByText(/spend cap per agent: \$50\.00/)).toBeTruthy();
  });
});
