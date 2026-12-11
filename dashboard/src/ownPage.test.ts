// @vitest-environment jsdom
/**
 * Inside Hermes (the dashboard tab, the Desktop page) the page around the app is the host app's: the app reads
 * nothing from its address and writes nothing to its address, history or title. ownPage.ts is the one module that
 * touches the page, and only where the page is the app's own (the local console, a relay's page).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as hosted from "./ownPage.hosted";
import * as own from "./ownPage";

type Fs = { readFileSync(p: string, enc: "utf8"): string; readdirSync(p: string, o: { recursive: true }): string[] };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const SRC = `${proc.cwd()}/src`;
const FILES = fs.readdirSync(SRC, { recursive: true })
  .filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\.tsx?$/.test(f) && !f.endsWith(".d.ts"))
  .map((f) => ({ file: f.replace(/\\/g, "/"), text: fs.readFileSync(`${SRC}/${f}`, "utf8") }));

/** What only a page of the app's own may do: write the address or the history, send the host's router an event,
 *  set the title, read the query or the hash, read the host app's own markers. */
const PAGE_STATE = new RegExp([
  String.raw`history\s*\.\s*(?:pushState|replaceState|back|forward|go)\b`,
  String.raw`location\s*\.\s*(?:hash|href|search|pathname)\s*=(?!=)`,
  String.raw`location\s*\.\s*(?:assign|replace|reload)\s*\(`,
  String.raw`location\s*\.\s*(?:search|hash)\b`,
  String.raw`PopStateEvent|popstate|hashchange`,
  String.raw`document\s*\.\s*title\s*=(?!=)`,
  String.raw`documentElement|hermesDesktopHost`,
].join("|"));

/** The `window` members a test watches for a write. */
function watchPage() {
  return {
    push: vi.spyOn(window.history, "pushState"),
    replace: vi.spyOn(window.history, "replaceState"),
    back: vi.spyOn(window.history, "back"),
    dispatched: vi.spyOn(window, "dispatchEvent"),
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  delete (window as { __EMPORIA_HERMES_SDK__?: unknown }).__EMPORIA_HERMES_SDK__;
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  document.title = "";
});

describe("the one module that touches the page", () => {
  it("is the only source file that writes the address, history or title, or reads the query or hash", () => {
    // main.tsx is the local console's own entry (never in a Hermes bundle): it reads its page's `?as=`.
    const allowed = new Set(["ownPage.ts", "main.tsx"]);
    const found = FILES.filter(({ file, text }) => !allowed.has(file)
      && PAGE_STATE.test(text.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, ""))).map(({ file }) => file);
    expect(found).toEqual([]);
  });

  it("has a stand-in for the Hermes builds with the same names, which does nothing", () => {
    expect(Object.keys(hosted).sort()).toEqual(Object.keys(own).sort());
    for (const k of Object.keys(own) as (keyof typeof own)[]) expect(typeof hosted[k]).toBe(typeof own[k]);
    const stand = fs.readFileSync(`${SRC}/ownPage.hosted.ts`, "utf8").replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, "");
    expect(stand).not.toMatch(/window|document|location|history/);
    window.history.replaceState({ host: 1 }, "", "/?as=alpha&capture=1#/arena");
    const page = watchPage();
    expect(hosted.OWN_PAGE).toBe(false);
    expect([hosted.pageSearch(), hosted.pageHash(), hosted.pageHasHistory(), hosted.pushPageHash("#/x")]).toEqual(["", "", false, false]);
    hosted.replacePageHash("#/x"); hosted.setPageHash("#/x"); hosted.pageBack(); hosted.reloadPageAs("beta"); hosted.setPageTitle("x");
    hosted.onPageHashChange(() => undefined)();
    expect(page.push).not.toHaveBeenCalled();
    expect(page.replace).not.toHaveBeenCalled();
    expect(page.back).not.toHaveBeenCalled();
    expect(window.location.href).toBe(`${window.location.origin}/?as=alpha&capture=1#/arena`);
    expect(document.title).toBe("");
  });

  it("both Hermes builds swap it in, and the console's build does not", () => {
    const read = (f: string) => fs.readFileSync(`${proc.cwd()}/${f}`, "utf8");
    expect(read("buildMeta.ts")).toContain('replacement: path.resolve("src/ownPage.hosted.ts")');
    for (const f of ["vite.plugin.config.ts", "vite.desktop.config.ts"]) expect(read(f)).toMatch(/alias: \[[^\]]*HOSTED_PAGE_ALIAS/);
    expect(read("vite.config.ts")).not.toContain("ownPage");
  });
});

describe.each([
  ["the Hermes dashboard tab", () => { (window as { __EMPORIA_HERMES_SDK__?: unknown }).__EMPORIA_HERMES_SDK__ = { authedFetch: fetch, buildWsUrl: async () => "ws://x" }; }],
  ["the Hermes Desktop page", () => { vi.stubEnv("VITE_EMPORIA_MODE", "desktop"); }],
])("inside %s", (_name, enter) => {
  beforeEach(() => {
    window.history.replaceState({ host: "state" }, "", "/emporia?profile=alpha&as=beta&capture=1&tint=blue#/arena/games/s-9");
    enter();
    vi.resetModules();
  });

  it("the page is not the app's own, as transport's IN_HERMES says", async () => {
    const [{ OWN_PAGE }, { IN_HERMES }] = [await import("./ownPage"), await import("./transport")];
    expect(IN_HERMES).toBe(true);
    expect(OWN_PAGE).toBe(false);
  });

  it("routes live in memory: the host's address and history are neither read nor written", async () => {
    const page = watchPage();
    const hashChanged = vi.fn();
    window.addEventListener("hashchange", hashChanged);
    const route = await import("./dashboardRoute");
    expect(route.currentHash()).toBe("#/home");                 // not the host's `#/arena/games/s-9`
    const heard = vi.fn();
    const off = route.onRouteChange(heard);
    route.goToHash("#/arena/games/s-1");
    expect(heard).toHaveBeenCalledTimes(1);
    expect(route.routeFromHash()).toMatchObject({ view: "games", sessionId: "s-1" });
    route.syncHash("season");
    route.pushHash("#/agora/post/p1");
    route.replaceHash("#/agora/post/p1?reply=p2");
    expect(route.currentHash()).toBe("#/agora/post/p1?reply=p2");
    expect(route.canGoBack()).toBe(false);
    route.goBack();
    off();
    await new Promise((r) => setTimeout(r, 0));
    window.removeEventListener("hashchange", hashChanged);
    expect(hashChanged).not.toHaveBeenCalled();
    expect(page.push).not.toHaveBeenCalled();
    expect(page.replace).not.toHaveBeenCalled();
    expect(page.back).not.toHaveBeenCalled();
    expect(page.dispatched).not.toHaveBeenCalled();
    expect(window.location.href).toBe(`${window.location.origin}/emporia?profile=alpha&as=beta&capture=1&tint=blue#/arena/games/s-9`);
    expect(window.history.state).toEqual({ host: "state" });
  });

  it("the host's query picks no viewer and no capture mode, and the title is left alone", async () => {
    sessionStorage.setItem("emporia_viewer", "alpha");
    const { VIEWER_ID } = await import("./relayEnv");
    expect(VIEWER_ID === "beta").toBe(false);                   // `?as=beta` is not ours to read
    const capture = await import("./capture");
    expect([capture.CAPTURE, capture.PARAM_TINT]).toEqual([false, null]);
    (await import("./ownPage")).setPageTitle("(2) Emporia");
    expect(document.title).toBe("");
  });
});

describe("on a page of the app's own (the local console, a relay's page)", () => {
  beforeEach(() => { vi.resetModules(); });

  it("the route is the page's hash, Back walks what the app pushed, and `?as=` reloads as that viewer", async () => {
    window.history.replaceState(null, "", "/?as=beta&capture=1#/arena");
    const page = await import("./ownPage");
    expect(page.OWN_PAGE).toBe(true);
    expect([page.pageSearch(), page.pageHash()]).toEqual(["?as=beta&capture=1", "#/arena"]);
    const route = await import("./dashboardRoute");
    expect(route.currentHash()).toBe("#/arena");
    expect(route.canGoBack()).toBe(false);                      // the app has pushed nothing yet
    route.pushHash("#/agora/post/p1");
    expect(window.location.hash).toBe("#/agora/post/p1");
    expect(route.canGoBack()).toBe(true);
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
    route.goBack();
    expect(back).toHaveBeenCalledTimes(1);
    route.replaceHash("#/agora/post/p1?reply=p2");
    expect(window.location.hash).toBe("#/agora/post/p1?reply=p2");
    expect((await import("./relayEnv")).VIEWER_ID).toBe("beta");
    expect((await import("./capture")).CAPTURE).toBe(true);
    page.setPageTitle("(2) Emporia");
    expect(document.title).toBe("(2) Emporia");
  });
});
