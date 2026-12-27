/**
 * The four themes × seven tints, computed from the palette table (theme/tokens.ts) the CSS mirrors:
 * text and accent-as-text reach WCAG AA (4.5:1) on the canvas and the panel, chips reach it too, and
 * dashboard.css / the kit's global.css / badges.css carry the same numbers. Set THEME_CONTRAST_TABLE=1
 * to print the table.
 */
import { describe, expect, it } from "vitest";
import { contrast, type Gamut } from "./badges/color.ts";
import { TINTS, TINT_LABELS } from "./themeConfig.ts";
import {
  WHITE_INK, LIGHT_PANEL, rgbHex, deepPalette, lightPalette, pastelPalette, vividPalette, PASTEL_INK, PASTEL_PAGES, TINT_COLORS, COMPANIONS,
} from "./theme/tokens.ts";
import { themeColors, type ThemeName } from "./badges/tokens.ts";
import { hexToRgb } from "./badges/color.ts";

type Fs = { readFileSync(p: string, enc: "utf8"): string };
const proc = (globalThis as unknown as { process: { cwd(): string; getBuiltinModule(m: string): unknown } }).process;
const fs = proc.getBuiltinModule("node:fs") as Fs;
const read = (f: string) => fs.readFileSync(`${proc.cwd()}/src/${f}`, "utf8");
// The theme rules (the look's and the kit's) are generated: theme/theme.generated.css, from theme/tokens.ts.
const DASH = read("theme/theme.generated.css");
const KIT = DASH;

const AA = 4.5;
const THEMES: ThemeName[] = ["light", "pastel", "vivid", "dark"];

describe("contrast of every tint in every theme", () => {
  for (const gamut of ["css", "clip"] as Gamut[]) {
    it(`text, accent text and chips reach ${AA}:1 on the canvas and the panel (${gamut} gamut)`, () => {
      const fails: string[] = [];
      for (const theme of THEMES) for (const tint of TINTS) {
        const t = themeColors("animatic", theme, tint, gamut);
        for (const s of t.surfaces.filter((x) => x.name !== "wash")) {
          for (const [what, rgb] of [["text", t.ink], ["accent text", t.accent]] as const) {
            const r = contrast(rgb, s.rgb);
            if (r < AA) fails.push(`${theme} ${TINT_LABELS[tint]} ${what} on ${s.name}: ${r.toFixed(2)}`);
          }
        }
        const chip = contrast(t.fill.ink, t.fill.bg);
        if (chip < AA) fails.push(`${theme} ${TINT_LABELS[tint]} chip: ${chip.toFixed(2)}`);
      }
      expect(fails).toEqual([]);
    });
  }

  // A reply a link names is washed, and its name tag is in the accent.
  for (const gamut of ["css", "clip"] as Gamut[]) {
    it(`accent text reaches ${AA}:1 on the wash (${gamut} gamut)`, () => {
      const fails: string[] = [];
      for (const theme of THEMES) for (const tint of TINTS) {
        const t = themeColors("animatic", theme, tint, gamut);
        const r = contrast(t.accent, t.surfaces.find((s) => s.name === "wash")!.rgb);
        if (r < AA) fails.push(`${theme} ${TINT_LABELS[tint]}: ${r.toFixed(2)}`);
      }
      expect(fails).toEqual([]);
    });
  }

  it("prints the table when asked", () => {
    const rows: string[] = ["theme | tint | canvas | panel | text | accent | text/canvas | text/panel | accent/canvas | accent/panel | chip"];
    for (const theme of ["vivid", "dark"] as const) for (const tint of TINTS) {
      const p = (theme === "vivid" ? vividPalette : deepPalette)(tint);
      rows.push([theme, TINT_LABELS[tint], rgbHex(p.bg), rgbHex(p.panel), rgbHex(p.text), rgbHex(p.accent),
        contrast(p.text, p.bg).toFixed(2), contrast(p.text, p.panel).toFixed(2),
        contrast(p.accent, p.bg).toFixed(2), contrast(p.accent, p.panel).toFixed(2), contrast(p.fillInk, p.fill).toFixed(2)].join(" | "));
    }
    expect(rows).toHaveLength(15);
    if ((proc as unknown as { env: Record<string, string> }).env.THEME_CONTRAST_TABLE) console.info(rows.join("\n"));
  });
});

describe("the green themes are the video's exact colors", () => {
  it("vivid green: #2ae13f / #2ae13f (flat) / #001b00", () => {
    const p = vividPalette("tint-green");
    expect([p.bg, p.panel, p.text, p.border, p.accent].map(rgbHex)).toEqual(["#2ae13f", "#2ae13f", "#001b00", "#001b00", "#001b00"]);
  });
  it("deep green: #001b00 / #0b2a0b / #1d4a1d / #d8ffd8, accent #2ae13f", () => {
    const p = deepPalette("tint-green");
    expect([p.bg, p.panel, p.border, p.text, p.accent].map(rgbHex)).toEqual(["#001b00", "#0b2a0b", "#1d4a1d", "#d8ffd8", "#2ae13f"]);
  });
});

describe("the CSS carries the palette", () => {
  it("dashboard.css: deep green is pinned, the generic deep formula and the vivid one are written", () => {
    expect(DASH).toMatch(/body\.e-look\.theme-dark\.tint-green \{[^}]*--theme-background: #001b00;[^}]*--theme-background-modal: #0b2a0b;[^}]*--theme-border: #1d4a1d;[^}]*--theme-text: #d8ffd8;[^}]*--theme-focused-foreground: #2ae13f;/);
    expect(DASH).toContain("--theme-background: oklch(from var(--anim-tint) 0.192 calc(c * 0.243) h);");
    expect(DASH).toContain("--theme-background-modal: oklch(from var(--anim-tint) 0.253 calc(c * 0.243) h);");
    expect(DASH).toContain("--theme-border: oklch(from var(--anim-tint) 0.366 calc(c * 0.328) h);");
    expect(DASH).toContain("--theme-text: oklch(from var(--anim-tint) 0.962 calc(c * 0.243) h);");
    expect(DASH).toContain("--vv-panel: oklch(from var(--anim-tint) calc(l - 0.082) calc(c * 0.91) h);");
    expect(DASH).toMatch(/body\.e-look\.theme-vivid\.tint-green \{ --vv-ink: #001b00; --vv-panel: #2ae13f; \}/);
  });

  it("the vivid rules name the same tints for white ink and the lighter panel as the table", () => {
    expect(WHITE_INK).toEqual(["tint-blue", "tint-red", "tint-purple"]);
    expect(LIGHT_PANEL).toEqual(["tint-orange", "tint-charcoal"]);
    expect(DASH).toContain("body.e-look.theme-vivid.tint-blue,\nbody.e-look.theme-vivid.tint-red,\nbody.e-look.theme-vivid.tint-purple { --vv-ink: #fff; }");
    // The dark theme's chip ink is white on the same tints (crimson was missing here: dark red ink on crimson chips).
    expect(DASH).toContain("body.e-look.theme-dark.tint-blue,\nbody.e-look.theme-dark.tint-red,\nbody.e-look.theme-dark.tint-purple { --anim-ink: #fff; }");
    expect(DASH).toContain("body.e-look.theme-vivid.tint-orange,\nbody.e-look.theme-vivid.tint-charcoal { --vv-panel: color-mix(in srgb, var(--anim-tint) 80%, white); }");
  });

  it("the kit's global.css has the same three ramps for every tint", () => {
    for (const t of TINTS) {
      expect(KIT).toContain(`body.theme-vivid.${t}`);
      expect(KIT).toContain(`body.theme-dark.${t}`);
      expect(KIT).toContain(`body.theme-light.${t}`);
    }
    expect(KIT).toContain("--theme-background: oklch(from var(--tint) 0.192 calc(c * 0.243) h);");
    expect(KIT).toContain("body.theme-vivid.tint-green { --vv-ink: #001b00; --vv-panel: #2ae13f; }");
    expect(KIT).toMatch(/body\.theme-dark\.tint-green \{[^}]*--theme-text: #d8ffd8;[^}]*--theme-focused-foreground: #2ae13f;/);
  });

  it("no amber is left as a color in the look, the kit, the badges or the theme config", () => {
    for (const f of ["dashboard.css", "ui/kit/global.css", "theme/theme.generated.css", "badges/badges.css", "badges/tokens.ts", "theme/themes.ts", "theme/tokens.ts"]) {
      expect(read(f), f).not.toMatch(/#f0a832|#f5b84a/i);
    }
    expect(read("badges/tokens.ts")).not.toMatch(/\bAMBER\b/);
  });
});

describe("the chat sender names", () => {
  it(`every companion reads (${AA}:1) where a name sits: the light tone on the dark theme's canvas and panel, the deep tone on the light theme's, in every tint`, () => {
    const fails: string[] = [];
    for (const tint of TINTS) {
      const dark = themeColors("animatic", "dark", tint), light = themeColors("animatic", "light", tint);
      for (const other of TINTS) {
        const c = COMPANIONS[other];
        for (const s of dark.surfaces.filter((x) => x.name !== "wash")) {
          const r = contrast(hexToRgb(c.light), s.rgb);
          if (r < AA) fails.push(`dark ${TINT_LABELS[tint]} ${TINT_LABELS[other]} light on ${s.name}: ${r.toFixed(2)}`);
        }
        for (const s of light.surfaces.filter((x) => x.name !== "wash")) {
          const r = contrast(hexToRgb(c.deep), s.rgb);
          if (r < AA) fails.push(`light ${TINT_LABELS[tint]} ${TINT_LABELS[other]} deep on ${s.name}: ${r.toFixed(2)}`);
        }
      }
    }
    expect(fails).toEqual([]);
  });

  it("the kit's body.tint-* rules set --tint-light and --tint-deep to theme/tokens.ts", () => {
    for (const t of TINTS) {
      const rule = KIT.match(new RegExp(`body\\.${t} \\{[^}]*\\}`));
      expect(rule, t).not.toBeNull();
      expect(rule![0], t).toContain(`--tint-light: ${COMPANIONS[t].light};`);
      expect(rule![0], t).toContain(`--tint-deep: ${COMPANIONS[t].deep};`);
    }
  });

  it("the accent in the dark theme is the light companion (green pinned) and in the light theme the deep one", () => {
    for (const tint of TINTS) {
      expect(rgbHex(deepPalette(tint).accent), tint).toBe(tint === "tint-green" ? "#2ae13f" : COMPANIONS[tint].light);
      expect(rgbHex(themeColors("animatic", "light", tint).accent), tint).toBe(COMPANIONS[tint].deep);
    }
  });
});

describe("pastel: a colored page and panel per tint, and black", () => {
  const AAA = 7;
  it(`black text, heads, labels, frames and lines reach ${AAA}:1 on every tint's page, panel and fill; every color is from PASTEL_PAGES or black`, () => {
    const fails: string[] = [];
    for (const tint of TINTS) {
      const p = pastelPalette(tint);
      expect([rgbHex(p.bg), rgbHex(p.panel)], tint).toEqual([PASTEL_PAGES[tint].bg, PASTEL_PAGES[tint].panel]);
      // the fill (label chips, bars, the active tab) is the panel color; text, ink, frame and head are all black
      expect([rgbHex(p.fill), rgbHex(p.text), rgbHex(p.fillInk), rgbHex(p.border), rgbHex(p.accent)], tint)
        .toEqual([PASTEL_PAGES[tint].panel, PASTEL_INK, PASTEL_INK, PASTEL_INK, PASTEL_INK]);
      for (const [what, bg] of [["page", p.bg], ["panel", p.panel], ["fill", p.fill]] as const) {
        for (const [kind, c] of [["text", p.text], ["frame", p.border], ["head", p.accent], ["bar ink", p.fillInk]] as const) {
          const r = contrast(c, bg);
          if (r < AAA) fails.push(`${tint} ${kind} on the ${what}: ${r.toFixed(2)} < ${AAA}`);
        }
      }
    }
    expect(fails).toEqual([]);
  });

  it("the generated CSS writes each tint's page, panel, fill and black", () => {
    for (const t of TINTS) {
      expect(DASH).toContain(`body.theme-pastel.${t} {\n  --theme-overlay: var(--color-black-alpha-40);\n  --theme-background: ${PASTEL_PAGES[t].bg};\n  --theme-background-modal: ${PASTEL_PAGES[t].panel};`);
      expect(DASH).toMatch(new RegExp(`body\\.e-look\\.theme-pastel\\.${t} \\{[^}]*--theme-border: ${PASTEL_INK};[^}]*--anim-fill: ${PASTEL_PAGES[t].panel};\\n  --anim-line: ${PASTEL_INK};\\n  --anim-ink: ${PASTEL_INK};`));
    }
  });
});

describe("pastel: the fills carry a black frame", () => {
  const CSS = read("dashboard.css");
  const rule = CSS.slice(CSS.indexOf(".e-look.theme-pastel :is("));
  const head = rule.slice(0, rule.indexOf("}") + 1);

  it("every chip, bar and the active tab draws the inset --anim-line frame (black on pastel), through one rule", () => {
    for (const sel of [".e-now__label", ".e-intro__title", ".e-status-chip.is-ok", ".e-hcard__caption", ".e-section-tab.is-active", ".e-rail-item--card.is-selected"]) {
      expect(head, sel).toContain(sel);
    }
    expect(head).toContain("box-shadow: inset 0 0 0 1px var(--anim-line);");
    expect(DASH).toMatch(/body\.e-look\.theme-pastel\.tint-blue \{[^}]*--anim-line: #000000;/);
  });

  it("the active tab is not dimmed, so its black text stays black", () => {
    expect(CSS).toContain(".e-look.theme-pastel .e-section-tab.is-active { opacity: 1; }");
  });
});

describe("light: purple's fill is the lavender", () => {
  for (const gamut of ["css", "clip"] as Gamut[]) {
    it(`is #dc97fb (purple's light companion) with the light ink at ${AA}:1; the other fills stay soft, the wash too (${gamut} gamut)`, () => {
      const p = lightPalette("tint-purple", gamut);
      expect(rgbHex(p.fill)).toBe("#dc97fb");
      expect(rgbHex(p.fill)).toBe(PASTEL_PAGES["tint-purple"].bg);
      expect(contrast(p.fillInk, p.fill)).toBeGreaterThanOrEqual(AA);
      expect(contrast(p.accent, p.fill)).toBeGreaterThanOrEqual(AA);
      const blue = lightPalette("tint-blue", gamut);
      expect(rgbHex(blue.fill)).not.toBe(TINT_COLORS["tint-blue"]);   // soft, not the bright tint
      expect(DASH).toContain("body.e-look.theme-light.tint-purple { --anim-fill: #dc97fb; }");
      expect(DASH).not.toMatch(/body\.e-look\.theme-light\.tint-(green|blue|red|orange|charcoal) \{[^}]*--anim-fill/);
    });
  }
});

describe("cream, the seventh tint (the user's colors, 11-24)", () => {
  const T = "tint-cream" as const;
  it("is last in the cycle, gold, with the pastel color as its light companion and #6b5a24 as its deep", () => {
    expect(TINTS[TINTS.length - 1]).toBe(T);
    expect(TINT_COLORS[T]).toBe("#f5c518");
    expect(COMPANIONS[T]).toEqual({ light: "#f2e49a", deep: "#6b5a24" });
  });
  for (const gamut of ["css", "clip"] as Gamut[]) {
    it(`light: page #feffef, gold chip with #241b00 on it (${gamut} gamut)`, () => {
      const p = lightPalette(T, gamut);
      expect([rgbHex(p.bg), rgbHex(p.fill), rgbHex(p.fillInk)]).toEqual(["#feffef", "#f5c518", "#241b00"]);
      expect(contrast(p.fillInk, p.fill)).toBeGreaterThanOrEqual(AA);
      expect(DASH).toContain("body.e-look.theme-light.tint-cream { --anim-fill: #f5c518; --anim-ink: #241b00; }");
    });
    it(`vivid: gold page, #e5b508 panel, #241b00 ink (${gamut} gamut)`, () => {
      const p = vividPalette(T, gamut);
      expect([rgbHex(p.bg), rgbHex(p.panel), rgbHex(p.text)]).toEqual(["#f5c518", "#e5b508", "#241b00"]);
      expect(DASH).toContain("body.e-look.theme-vivid.tint-cream { --vv-ink: #241b00; --vv-panel: #e5b508; }");
    });
  }
  it("pastel: page #f2e49a, panel #e2d48a, black on both", () => {
    const p = pastelPalette(T);
    expect([rgbHex(p.bg), rgbHex(p.panel), rgbHex(p.text)]).toEqual(["#f2e49a", "#e2d48a", PASTEL_INK]);
  });
  it("dark: the deep ramp of gold, with the pastel color as the accent", () => {
    expect(rgbHex(deepPalette(T).accent)).toBe("#f2e49a");
    expect(DASH).toContain("body.tint-cream {\n  --tint: #f5c518;\n  --tint-light: #f2e49a;\n  --tint-deep: #6b5a24;");
  });
});
