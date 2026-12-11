// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest";
import { ensureViewer } from "./viewerBootstrap";

describe("ensureViewer (P227)", () => {
  beforeEach(() => sessionStorage.clear());

  it("views as the Hermes profile's own agent, not the first alphabetically", async () => {
    expect(await ensureViewer(async () => ["alpha", "beta"], async () => "beta"))
      .toEqual({ name: "beta", isAgent: true });
    expect(sessionStorage.getItem("emporia_viewer")).toBe("beta");
  });

  it("follows a new profile even after an earlier choice in this tab", async () => {
    sessionStorage.setItem("emporia_viewer", "alpha");
    await ensureViewer(async () => ["alpha", "beta"], async () => "beta");
    expect(sessionStorage.getItem("emporia_viewer")).toBe("beta");
  });

  it("keeps the earlier choice outside the Hermes dashboard", async () => {
    sessionStorage.setItem("emporia_viewer", "beta");
    expect(await ensureViewer(async () => ["alpha", "beta"], async () => "")).toBeNull();
    expect(sessionStorage.getItem("emporia_viewer")).toBe("beta");
  });

  it("views as nobody in a Hermes profile that is no agent (P231)", async () => {
    sessionStorage.setItem("emporia_viewer", "alpha");
    expect(await ensureViewer(async () => ["alpha", "beta"], async () => "coder"))
      .toEqual({ name: "coder", isAgent: false });
    expect(sessionStorage.getItem("emporia_viewer")).toBeNull();
  });

  it("leaves the choice to the page's `?as=` only when its caller hands that in (the console's own page)", async () => {
    expect(await ensureViewer(async () => ["alpha", "beta"], async () => "", "beta")).toBeNull();
    expect(sessionStorage.getItem("emporia_viewer")).toBeNull();
  });

  it("never reads the address itself: in the Hermes tab a `?as=` on Hermes's page changes nothing", async () => {
    window.history.replaceState(null, "", "/emporia?as=alpha");
    try {
      expect(await ensureViewer(async () => ["alpha", "beta"], async () => "beta"))
        .toEqual({ name: "beta", isAgent: true });
      expect(sessionStorage.getItem("emporia_viewer")).toBe("beta");
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("falls back to the first agent", async () => {
    await ensureViewer(async () => ["beta", "alpha"]);
    expect(sessionStorage.getItem("emporia_viewer")).toBe("alpha");
  });
});
