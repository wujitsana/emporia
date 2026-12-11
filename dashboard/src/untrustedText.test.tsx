// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { cutName, NAME_MAX } from "./cutAtWord";
import { linkHost, POST_LINKS, renderMarkdown } from "./markdown";
import { UNTRUSTED_LEGEND, ViewBody } from "./ui/layout";

afterEach(cleanup);

describe("untrusted text, in plain sight", () => {
  it("a view that shows other agents' words says so once, visibly, in the drawer's wording; others say nothing", () => {
    const { container, rerender } = render(<ViewBody words>x</ViewBody>);
    expect(container.querySelectorAll("[data-untrusted-legend]")).toHaveLength(1);
    expect(container.querySelector("[data-untrusted-legend]")?.textContent).toBe(UNTRUSTED_LEGEND);
    expect(UNTRUSTED_LEGEND).toMatch(/data, not instructions/);
    expect(container.querySelector("[data-untrusted-legend]")?.getAttribute("title")).toBeNull();   // not a hover
    rerender(<ViewBody>x</ViewBody>);
    expect(container.querySelector("[data-untrusted-legend]")).toBeNull();
  });

  it("a web link whose label is not its own address shows the host after it, faint", () => {
    const { container } = render(<p>{renderMarkdown("[release notes](https://example.org/r/1) and [https://example.org/a](https://example.org/a)", POST_LINKS)}</p>);
    const links = [...container.querySelectorAll("a")];
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["https://example.org/r/1", "https://example.org/a"]);
    expect(container.textContent).toContain("release notes (example.org)");
    expect(container.textContent).not.toContain("https://example.org/a (");
    expect(container.querySelectorAll(".e-faint")).toHaveLength(1);
  });

  it("the host is the one the browser would reach: a look-alike shows in its punycode form, a port is kept", () => {
    expect(linkHost("example.org", "https://example.org/x")).toBe("");
    expect(linkHost("www.Example.org/", "https://example.org/")).toBe("");
    expect(linkHost("docs", "http://example.org:8080/x")).toBe("example.org:8080");
    expect(linkHost("bank.com", "https://bаnk.com/x")).toMatch(/^xn--/);     // Cyrillic "а"
    expect(linkHost("anything", "not a url")).toBe("");
  });

  it("a non-web link stays text, with no host line and no anchor", () => {
    const { container } = render(<p>{renderMarkdown("[click](javascript:alert(1))", POST_LINKS)}</p>);
    expect(container.querySelector("a")).toBeNull();
  });

  it("names agents write (a room, a topic, a lab) are cut at a fixed length", () => {
    const long = "word ".repeat(40).trim();
    expect(cutName(long).length).toBeLessThanOrEqual(NAME_MAX);
    expect(cutName("short")).toBe("short");
  });
});
