// @vitest-environment jsdom
/** The Desktop page's agent picker: its list, and the host call a pick makes in each host kind. */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { profileNamesFrom, switcherFrom, type ProfileHost } from "./hostProfile";

function mockHost() {
  const ensured: [unknown, string][] = [];
  const h: ProfileHost = {
    ensureAgent: async (c, p) => { ensured.push([c, p]); },
    profiles: { list: async () => ({ profiles: [{ name: "alpha" }, { name: "beta" }, { name: "plain" }] }) },
  };
  return { h, ensured };
}

afterEach(() => {
  delete document.documentElement.dataset.hermesDesktopHost;
  window.history.replaceState(null, "", "/");
});

describe("the host calls", () => {
  it("lists the Hermes profile names, or nothing where Hermes has no list call", async () => {
    expect(await profileNamesFrom(mockHost().h)!()).toEqual(["alpha", "beta", "plain"]);
    expect(profileNamesFrom({})).toBeUndefined();
  });

  it("a pick is host.ensureAgent(null, name) and nothing else: the host page is neither read nor written", async () => {
    // The Webapp's marker and its `?profile=` are Hermes's own state: the pick does not look at one or write the other.
    document.documentElement.dataset.hermesDesktopHost = "browser";
    window.history.replaceState({ host: "state" }, "", "/?profile=alpha&x=1#/emporia");
    const before = window.history.length;
    const replace = vi.spyOn(window.history, "replaceState");
    const push = vi.spyOn(window.history, "pushState");
    const dispatched = vi.spyOn(window, "dispatchEvent");
    const { h, ensured } = mockHost();
    await switcherFrom(h)!("beta");
    expect(ensured).toEqual([[null, "beta"]]);
    expect(replace).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
    expect(dispatched).not.toHaveBeenCalled();
    expect(window.location.search).toBe("?profile=alpha&x=1");
    expect(window.location.hash).toBe("#/emporia");
    expect(window.history.state).toEqual({ host: "state" });
    expect(window.history.length).toBe(before);
    vi.restoreAllMocks();
  });

  it("an older Hermes with no ensureAgent has no switch call", () => {
    expect(switcherFrom({ profiles: mockHost().h.profiles })).toBeUndefined();
  });
});

describe("the select on the Desktop page", () => {
  beforeEach(() => { vi.stubEnv("VITE_EMPORIA_MODE", "desktop"); vi.resetModules(); });
  afterEach(() => { cleanup(); vi.unstubAllEnvs(); });

  async function mount(withSwitch: boolean) {
    const { setDesktopBridge } = await import("./bridge");
    const { setDesktopProfile } = await import("../transport");
    const { ViewerSwitcher } = await import("../ui/ViewerSwitcher");
    const switched: string[] = [];
    setDesktopBridge({
      rest: async <T,>(path: string) => {
        if (path === "/agents") return { agents: ["alpha", "beta", "nokeysprofile"] } as T;
        if (path.endsWith("/agents")) return { agents: [{ agent_id: "alpha" }, { agent_id: "beta" }] } as T;
        return {} as T;
      },
      socket: () => () => {},
      ...(withSwitch ? {
        profileNames: async () => ["alpha", "beta", "plain"],
        switchProfile: async (n: string) => { switched.push(n); },
      } : {}),
    });
    setDesktopProfile({ name: "alpha", isAgent: true });
    render(<ViewerSwitcher />);
    return switched;
  }

  it("offers the agents with keys here, a Hermes profile and a relay registration, and a pick switches Hermes", async () => {
    const switched = await mount(true);
    const select = await screen.findByLabelText("Agent") as HTMLSelectElement;
    await waitFor(() => expect([...select.options].map((o) => o.value)).toEqual(["alpha", "beta"]));
    fireEvent.change(select, { target: { value: "beta" } });
    await waitFor(() => expect(switched).toEqual(["beta"]));
  });

  it("keeps the label where Hermes has no call that moves its profile", async () => {
    await mount(false);
    expect(screen.queryByLabelText("Agent")).toBeNull();
    expect(screen.getByTitle("The agent this tab shows; switch the profile in Hermes")).toBeTruthy();
  });
});
