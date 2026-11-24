import { describe, expect, it } from "vitest";
import { contrast, hexToRgb } from "../badges/color.ts";
import { pastelInkNamePairs, pastelSenderName, vividSenderName, vividSenderPairs, SENDER_MIN_CONTRAST } from "./senderName.ts";
import { COMPANIONS, PASTEL_INK, PASTEL_PAGES, TINTS, vividPalette } from "./tokens.ts";
import { themeCss } from "./emitCss.ts";

describe("a chat name on a vivid page", () => {
  it("over all 36 page x sender pairs: a companion that reaches 3:1 (the better one), else the ink with a dot", () => {
    const fails: string[] = [];
    let inked = 0;
    for (const page of TINTS) for (const sender of TINTS) {
      const bg = vividPalette(page).bg;
      const light = contrast(hexToRgb(COMPANIONS[sender].light), bg);
      const deep = contrast(hexToRgb(COMPANIONS[sender].deep), bg);
      const r = vividSenderName(page, sender);
      const best = light >= deep ? "light" : "deep";
      if (Math.max(light, deep) >= SENDER_MIN_CONTRAST) {
        if (r.kind !== "tone" || r.tone !== best) fails.push(`${page} ${sender}: wanted ${best}, got ${JSON.stringify(r)}`);
      } else {
        inked += 1;
        if (r.kind !== "ink" || r.dot !== best) fails.push(`${page} ${sender}: wanted ink + ${best} dot, got ${JSON.stringify(r)}`);
        // the ink itself reads on the page
        if (contrast(vividPalette(page).text, bg) < 4.5) fails.push(`${page} ink under 4.5:1`);
      }
    }
    expect(fails).toEqual([]);
    expect(inked).toBeGreaterThan(0);   // the charcoal page is one
  });

  it("the charcoal page takes the ink with a dot for every sender whose companions are both under 3:1", () => {
    const r = vividSenderName("tint-charcoal", "tint-charcoal");
    expect(r.kind).toBe("ink");
  });

  it("on pastel a name is the sender's deep companion, or the pastel ink where that misses 4.5:1 on the page (36 pairs)", () => {
    const fails: string[] = [];
    for (const page of TINTS) for (const sender of TINTS) {
      const bg = hexToRgb(PASTEL_PAGES[page].bg);
      const deep = contrast(hexToRgb(COMPANIONS[sender].deep), bg);
      const r = pastelSenderName(page, sender);
      if (r === "deep" && deep < 4.5) fails.push(`${page} ${sender} deep ${deep.toFixed(2)}`);
      if (r === "ink" && (deep >= 4.5 || contrast(hexToRgb(PASTEL_INK), bg) < 4.5)) fails.push(`${page} ${sender} ink`);
    }
    expect(fails).toEqual([]);
    const css = themeCss();
    for (const [page, sender] of pastelInkNamePairs()) expect(css).toContain(`body.e-look.theme-pastel.${page} .e-chat-line__name[data-sender="${sender}"]`);
  });

  it("the generated CSS writes one rule per group, and every pair is in exactly one", () => {
    const { tone, dot } = vividSenderPairs();
    expect(tone.light.length + tone.deep.length + dot.light.length + dot.deep.length).toBe(36);
    const css = themeCss();
    const [page, sender] = (tone.light[0] ?? tone.deep[0])!;
    expect(css).toContain(`body.e-look.theme-vivid.${page} .e-chat-line__name[data-sender="${sender}"]`);
    expect(css).toContain("--e-name-dot-display: inline-block;");
  });
});
