/**
 * The three themes × six tints, computed from the palette table (themePalette.ts) the CSS mirrors:
 * text and accent-as-text reach WCAG AA (4.5:1) on the canvas and the panel, chips reach it too, and
 * dashboard.css / the kit's global.css / badges.css carry the same numbers. Set THEME_CONTRAST_TABLE=1
 * to print the table.
 */
import { describe, expect, it } from "vitest";
import { contrast, type Gamut } from "./badges/color.ts";
import { TINTS, TINT_LABELS } from "./themeConfig.ts";
import { WHITE_INK, LIGHT_PANEL, rgbHex, deepPalette, lightPalette, pastelPalette, vividPalette } from "./themePalette.ts";
import { PASTEL_DEEP_HEAD, PASTEL_DEEP_LINE, PASTEL_INK, PASTEL_PAGES, TINT_COLORS } from "./theme/tokens.ts";
import { themeColors, type ThemeName } from "./badges/tokens.ts";
import { COMPANIONS } from "./palette.ts";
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

  it("prints the table when asked", () => {
    const rows: string[] = ["theme | tint | canvas | panel | text | accent | text/canvas | text/panel | accent/canvas | accent/panel | chip"];
    for (const theme of ["vivid", "dark"] as const) for (const tint of TINTS) {
      const p = (theme === "vivid" ? vividPalette : deepPalette)(tint);
      rows.push([theme, TINT_LABELS[tint], rgbHex(p.bg), rgbHex(p.panel), rgbHex(p.text), rgbHex(p.accent),
        contrast(p.text, p.bg).toFixed(2), contrast(p.text, p.panel).toFixed(2),
        contrast(p.accent, p.bg).toFixed(2), contrast(p.accent, p.panel).toFixed(2), contrast(p.fillInk, p.fill).toFixed(2)].join(" | "));
    }
    expect(rows).toHaveLength(13);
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

  it("the kit's body.tint-* rules set --tint-light and --tint-deep to palette.ts", () => {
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

describe("pastel: a colored page and panel per tint, vivid accents", () => {
  const NON_TEXT = 3;
  for (const gamut of ["css", "clip"] as Gamut[]) {
    it(`text ${AA}:1 (heads, bar ink, wash and hairline text too) and frames ${NON_TEXT}:1 on every tint's page and panel (${gamut} gamut)`, () => {
      const fails: string[] = [];
      for (const tint of TINTS) {
        const p = pastelPalette(tint, gamut);
        expect([rgbHex(p.bg), rgbHex(p.panel)], tint).toEqual([PASTEL_PAGES[tint].bg, PASTEL_PAGES[tint].panel]);
        expect(rgbHex(p.fill), tint).toBe(TINT_COLORS[tint]);
        expect(p.fillInk, tint).toEqual(vividPalette(tint, gamut).text);
        expect(rgbHex(p.border), tint).toBe(PASTEL_DEEP_LINE.includes(tint) ? COMPANIONS[tint].deep : TINT_COLORS[tint]);
        expect(rgbHex(p.accent), tint).toBe(PASTEL_DEEP_HEAD.includes(tint) ? COMPANIONS[tint].deep : PASTEL_INK);
        const checks: [string, number, number][] = [["bar ink on the fill", contrast(p.fillInk, p.fill), AA]];
        for (const [what, s] of [["page", p.bg], ["panel", p.panel]] as const) {
          checks.push([`text on the ${what}`, contrast(p.text, s), AA], [`head on the ${what}`, contrast(p.accent, s), AA], [`frame on the ${what}`, contrast(p.border, s), NON_TEXT]);
        }
        checks.push(["text on the panel (8.9)", contrast(p.text, p.panel), 8.9]);
        for (const [what, r, min] of checks) if (r < min) fails.push(`${tint} ${what}: ${r.toFixed(2)} < ${min}`);
      }
      expect(fails).toEqual([]);
    });
  }

  it("the generated CSS writes each tint's page and panel and the deep frame where the bright one is under 3:1", () => {
    for (const t of TINTS) {
      expect(DASH).toContain(`body.theme-pastel.${t} {\n  --theme-overlay: var(--color-black-alpha-40);\n  --theme-background: ${PASTEL_PAGES[t].bg};\n  --theme-background-modal: ${PASTEL_PAGES[t].panel};`);
    }
    expect(DASH).toMatch(/body\.e-look\.theme-pastel\.tint-green \{[^}]*--theme-border: var\(--tint-deep, #006c00\);[^}]*--anim-fill: var\(--anim-tint\);[^}]*--anim-ink: #001b00;/);
    expect(DASH).toMatch(/body\.e-look\.theme-pastel\.tint-blue \{[^}]*--anim-ink: #fff;/);
  });

  it("prints the pastel table when asked", () => {
    const rows = TINTS.map((tint) => {
      const p = pastelPalette(tint);
      return [TINT_LABELS[tint], rgbHex(p.bg), rgbHex(p.panel), rgbHex(p.border), rgbHex(p.accent), rgbHex(p.fill), rgbHex(p.fillInk),
        contrast(p.text, p.panel).toFixed(2), contrast(p.fillInk, p.fill).toFixed(2), contrast(p.border, p.panel).toFixed(2), contrast(p.accent, p.panel).toFixed(2)].join(" | ");
    });
    if ((proc as unknown as { env: Record<string, string> }).env.THEME_CONTRAST_TABLE) console.info("tint | page | panel | frame | head | fill | bar ink | text/panel | ink/fill | frame/panel | head/panel\n" + rows.join("\n"));
    expect(rows).toHaveLength(6);
  });
});
