/**
 * Tokens → CSS: the body.theme-*.tint-* rules, written to `theme.generated.css` by `npm run build:theme`
 * (a test fails when the committed file is out of date). Two layers, in this order:
 *
 * 1. the kit's (`body.theme-X.tint-Y`, `--tint`): every `--theme-*` token of the 4 themes x 6 tints;
 * 2. the look's (`body.e-look.theme-X.tint-Y`, `--anim-tint`, which is `--tint` or green): what the look
 *    restates for the app, which wins over the kit's where both set a token (its hairlines, and the `--anim-*`
 *    and `--e-*` tokens the look derives from the same ramps).
 *
 * The text of each value is the one the CSS had before it was generated (`themeBaseline.test.ts` holds it).
 */
import {
  COMPANIONS, DEEP, DEEP_GREEN, DEEP_HAIRLINE, FILL_L, LIGHT, LIGHT_HAIRLINE, LIGHT_FILL_PINS, LIGHT_INK_PINS, LIGHT_PANEL, LIGHT_PINS, LINE_L, TINT_COLORS, TINTS,
  PASTEL_INK, PASTEL_PAGES, PASTEL_SHARE, VIVID, VIVID_GREEN, VIVID_PINS, WASH, WHITE_HEX, WHITE_INK, type LightPin, type Step, type Tint,
} from "./tokens.ts";
import { vividSenderPairs } from "./senderName.ts";

type Decl = readonly [prop: string, value: string];
type Values = Record<string, string>;

const GREEN: Tint = "tint-green";
const KIT_TINT = "var(--tint)";
const LOOK_TINT = "var(--anim-tint)";
const pct = (x: number) => Math.round(x * 100);

const PROPS: Record<string, string> = {
  overlay: "--theme-overlay",
  background: "--theme-background",
  modal: "--theme-background-modal",
  footer: "--theme-background-modal-footer",
  input: "--theme-background-input",
  border: "--theme-border",
  subdued: "--theme-border-subdued",
  text: "--theme-text",
  button: "--theme-button",
  buttonText: "--theme-button-text",
  buttonFg: "--theme-button-foreground",
  buttonBg: "--theme-button-background",
  focused: "--theme-focused-foreground",
  focusedSubdued: "--theme-focused-foreground-subdued",
  windowBg: "--theme-window-background",
  windowShadow: "--theme-window-shadow",
};

/** The tokens of `keys`, in that order; a key the values lack is left out. */
const pick = (values: Values, keys: string[]): Decl[] =>
  keys.filter((k) => values[k] !== undefined).map((k) => [PROPS[k], values[k]]);

const KIT_KEYS = Object.keys(PROPS);
const dropKit = (...drop: string[]) => KIT_KEYS.filter((k) => !drop.includes(k));

const text = (sel: string | string[], decls: readonly Decl[], oneLine = false): string => {
  const head = Array.isArray(sel) ? sel.join(",\n") : sel;
  return oneLine
    ? `${head} { ${decls.map(([p, v]) => `${p}: ${v};`).join(" ")} }`
    : `${head} {\n${decls.map(([p, v]) => `  ${p}: ${v};`).join("\n")}\n}`;
};

const oklch = (from: string, [l, c]: Step, alpha?: number) =>
  `oklch(from ${from} ${l} calc(c * ${c}) h${alpha === undefined ? "" : ` / ${alpha}`})`;
const mix = (color: string, share: number) => `color-mix(in srgb, ${color} ${share}%, transparent)`;
const triplet = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)).join(" ");
const rgbAlpha = (h: string, a: number) => `rgb(${triplet(h)} / ${a})`;
const bodies = (theme: string, prefix = "body") => TINTS.map((t) => `${prefix}.theme-${theme}.${t}`);
const lookBodies = (theme: string, tints: readonly Tint[]) => tints.map((t) => `body.e-look.theme-${theme}.${t}`);

const OVERLAY = "var(--color-black-alpha-40)";

// The kit's own two themes, before a tint: the ANSI palette it was drawn from.
const NEUTRAL_LIGHT: Values = {
  overlay: OVERLAY, background: "var(--color-white)", modal: "var(--color-gray-89)", footer: "var(--color-gray-66)",
  input: "var(--color-gray-89)", border: "var(--color-gray-89)", subdued: "var(--color-gray-89-border-alpha)",
  text: "var(--color-black)", button: "var(--color-black)", buttonText: "var(--color-white)", buttonFg: "var(--color-gray-78)",
  buttonBg: "var(--color-gray-89)", focused: "var(--color-bright-green)", focusedSubdued: "var(--color-brand-alpha-50)",
  windowBg: "var(--color-gray-89)", windowShadow: "var(--color-gray-66)",
};
const NEUTRAL_DARK: Values = {
  overlay: OVERLAY, background: "var(--color-black)", modal: "var(--color-gray-23)", footer: "var(--color-gray-35)",
  input: "var(--color-gray-23)", border: "var(--color-gray-23)", subdued: "var(--color-gray-23-border-alpha)",
  text: "var(--color-white)", button: "var(--color-white)", buttonText: "var(--color-black)", buttonFg: "var(--color-gray-15)",
  buttonBg: "var(--color-gray-23)", focused: "oklch(from var(--ansi-13-fuchsia) 0.55 c h)",
  focusedSubdued: "oklch(from var(--ansi-13-fuchsia) 0.55 c h / 0.5)", windowBg: "var(--color-gray-23)", windowShadow: "var(--color-gray-15)",
};

// --- light ---------------------------------------------------------------------------------------------

const DEEP_TINT = `var(--tint-deep, ${COMPANIONS[GREEN].deep})`;
const LIGHT_FOCUS = { focused: DEEP_TINT, focusedSubdued: mix(DEEP_TINT, 50) };


function lightValues(from: string): Values {
  return {
    overlay: OVERLAY, background: oklch(from, LIGHT.canvas), modal: oklch(from, LIGHT.panel), footer: oklch(from, LIGHT.footer),
    input: oklch(from, LIGHT.canvas), border: oklch(from, LIGHT.border), subdued: oklch(from, LIGHT.panel),
    text: oklch(from, LIGHT.ink), button: oklch(from, LIGHT.ink), buttonText: oklch(from, LIGHT.canvas),
    buttonFg: oklch(from, LIGHT.footer), buttonBg: oklch(from, LIGHT.panel), ...LIGHT_FOCUS,
    windowBg: oklch(from, LIGHT.panel), windowShadow: oklch(from, LIGHT.shadow),
  };
}

/** A pinned page: the same tokens as values, the kit's subdued or the look's hairline. */
function lightPinValues(p: LightPin, hairline: boolean): Values {
  return {
    background: p.bg, modal: p.panel, footer: p.footer, input: p.bg, border: p.border, subdued: hairline ? p.hairline : p.subdued,
    buttonText: p.bg, buttonFg: p.buttonForeground!, buttonBg: p.panel, windowBg: p.panel, windowShadow: p.shadow!,
  };
}

function lightKit(): string[] {
  const out = [text(bodies("light"), pick(lightValues(KIT_TINT), KIT_KEYS))];
  for (const tint of TINTS.filter((t) => LIGHT_PINS[t])) {
    out.push(text(`body.theme-light.${tint}`, pick(lightPinValues(LIGHT_PINS[tint]!, false), dropKit("overlay", "text", "button", "focused", "focusedSubdued"))));
  }
  return out;
}

function lightLook(): string[] {
  const keys = ["background", "modal", "input", "border", "subdued", "text", "button", "buttonText", "focused", "focusedSubdued"];
  const out = [text("body.e-look.theme-light", pick({ ...lightValues(LOOK_TINT), subdued: oklch(LOOK_TINT, LIGHT_HAIRLINE) }, keys))];
  const pinKeys = ["background", "modal", "input", "border", "subdued", "buttonText"];
  for (const tint of TINTS.filter((t) => LIGHT_PINS[t])) out.push(text(`body.e-look.theme-light.${tint}`, pick(lightPinValues(LIGHT_PINS[tint]!, true), pinKeys)));
  for (const [tint, fill] of Object.entries(LIGHT_FILL_PINS)) {
    const ink = LIGHT_INK_PINS[tint as Tint];
    out.push(text(`body.e-look.theme-light.${tint}`, ink ? [["--anim-fill", fill], ["--anim-ink", ink]] : [["--anim-fill", fill]], true));
  }
  return out;
}

// --- pastel ----------------------------------------------------------------------------------------------

const over = (color: string, share: number, base: string) => `color-mix(in srgb, ${color} ${share}%, ${base})`;

/** One tint's pastel tokens: its page and panel from the table, black for the rest (frame, text, hairline over the page). */
function pastelValues(tint: Tint): Values {
  const { bg, panel } = PASTEL_PAGES[tint];
  const ink = PASTEL_INK;
  return {
    overlay: OVERLAY, background: bg, modal: panel, footer: over(ink, PASTEL_SHARE.footer, panel), input: bg, border: ink,
    subdued: over(ink, PASTEL_SHARE.hairline, bg), text: ink, button: ink, buttonText: bg, buttonFg: panel, buttonBg: panel,
    focused: ink, focusedSubdued: mix(ink, 50), windowBg: panel, windowShadow: mix(ink, 40),
  };
}

const pastelKit = (): string[] => TINTS.map((t) => text(`body.theme-pastel.${t}`, pick(pastelValues(t), KIT_KEYS)));

/** The look: fills (chips, bars, the active tab) are the tint's panel color, ink and line black. */
function pastelLook(): string[] {
  const keys = ["background", "modal", "input", "border", "subdued", "text", "button", "buttonText", "focused", "focusedSubdued"];
  return TINTS.map((t) => text(`body.e-look.theme-pastel.${t}`, [
    ...pick(pastelValues(t), keys), ["--anim-fill", PASTEL_PAGES[t].panel], ["--anim-line", PASTEL_INK], ["--anim-ink", PASTEL_INK],
  ]));
}

// --- dark (deep) ---------------------------------------------------------------------------------------

const LIGHT_TINT = `var(--tint-light, ${DEEP_GREEN.accent})`;
const DARK_FOCUS = { focused: LIGHT_TINT, focusedSubdued: mix(LIGHT_TINT, 50) };

function deepValues(from: string): Values {
  return {
    overlay: OVERLAY, background: oklch(from, DEEP.canvas), modal: oklch(from, DEEP.panel), footer: oklch(from, DEEP.panel),
    input: oklch(from, DEEP.panel), border: oklch(from, DEEP.border), subdued: oklch(from, DEEP.border, DEEP_HAIRLINE),
    text: oklch(from, DEEP.ink), button: oklch(from, DEEP.ink), buttonText: oklch(from, DEEP.canvas), buttonFg: oklch(from, DEEP.border),
    buttonBg: oklch(from, DEEP.panel), ...DARK_FOCUS, windowBg: oklch(from, DEEP.panel), windowShadow: oklch(from, DEEP.shadow),
  };
}

const G = DEEP_GREEN;
const DEEP_GREEN_VALUES: Values = {
  background: G.bg, modal: G.panel, footer: G.panel, input: G.panel, border: G.border, subdued: rgbAlpha(G.border, DEEP_HAIRLINE),
  text: G.text, button: G.text, buttonText: G.bg, buttonFg: G.border, buttonBg: G.panel, focused: G.accent,
  focusedSubdued: rgbAlpha(G.accent, 0.5), windowBg: G.panel, windowShadow: G.shadow,
};

const WHITE_INKED = TINTS.filter((t) => WHITE_INK.includes(t));

function darkKit(): string[] {
  return [
    text(bodies("dark"), pick(deepValues(KIT_TINT), KIT_KEYS)),
    text(`body.theme-dark.${GREEN}`, pick(DEEP_GREEN_VALUES, dropKit("overlay"))),
  ];
}

function darkLook(): string[] {
  const keys = ["background", "modal", "input", "border", "subdued", "text", "button", "buttonText", "focused", "focusedSubdued"];
  const generic: Decl[] = [
    ["--e-panel", oklch(LOOK_TINT, DEEP.panel)],
    ...pick({ ...deepValues(LOOK_TINT), subdued: mix("var(--theme-border)", pct(DEEP_HAIRLINE)) }, keys),
    ["--anim-line", `oklch(from ${LOOK_TINT} ${LINE_L.dark} c h)`],
    ["--anim-fill", LOOK_TINT],
    ["--anim-ink", oklch(LOOK_TINT, DEEP.canvas)],
  ];
  const green: Decl[] = [
    ["--e-panel", G.panel],
    ...pick(DEEP_GREEN_VALUES, ["background", "modal", "input", "border", "text", "button", "buttonText", "focused", "focusedSubdued"]),
    ["--anim-ink", G.bg],
  ];
  return [
    text("body.e-look.theme-dark", generic),
    text(lookBodies("dark", WHITE_INKED), [["--anim-ink", WHITE_HEX]], true),
    text(`body.e-look.theme-dark.${GREEN}`, green),
  ];
}

// --- vivid ---------------------------------------------------------------------------------------------

const VV_INK = "var(--vv-ink)";
const VV_PANEL = "var(--vv-panel)";
const WHITE_PANELED = TINTS.filter((t) => LIGHT_PANEL.includes(t));

function vividValues(from: string): Values {
  return {
    overlay: OVERLAY, background: from, modal: VV_PANEL, footer: VV_PANEL, input: VV_PANEL, border: VV_INK,
    subdued: mix(VV_INK, VIVID.hairline), text: VV_INK, button: VV_INK, buttonText: from, buttonFg: VV_PANEL, buttonBg: VV_PANEL,
    focused: VV_INK, focusedSubdued: mix(VV_INK, 50), windowBg: VV_PANEL, windowShadow: VV_INK,
  };
}

const vividVars = (from: string): Decl[] => [
  ["--vv-ink", oklch(from, VIVID.ink)],
  ["--vv-panel", `oklch(from ${from} calc(l - ${VIVID.panelDarker}) calc(c * ${VIVID.panelChroma}) h)`],
];

/** The rules that pin a tint's vivid ink and panel: the same on both layers but for the tint variable. */
function vividPins(prefix: (tints: readonly Tint[]) => string[], from: string): string[] {
  return [
    text(prefix(WHITE_PANELED), [["--vv-panel", `color-mix(in srgb, ${from} ${VIVID.panelWhite}%, white)`]], true),
    text(prefix(WHITE_INKED), [["--vv-ink", WHITE_HEX]], true),
    text(prefix([GREEN]), [["--vv-ink", VIVID_GREEN.ink], ["--vv-panel", VIVID_GREEN.panel]], true),
    ...Object.entries(VIVID_PINS).map(([t, p]) => text(prefix([t as Tint]), [["--vv-ink", p.ink], ["--vv-panel", p.panel]], true)),
  ];
}

const vividKit = (): string[] => [
  text(bodies("vivid"), [...vividVars(KIT_TINT), ...pick(vividValues(KIT_TINT), KIT_KEYS)]),
  ...vividPins((tints) => tints.map((t) => `body.theme-vivid.${t}`), KIT_TINT),
];

function vividLook(): string[] {
  const keys = ["background", "modal", "input", "border", "subdued", "text", "button", "buttonText", "focused", "focusedSubdued"];
  return [
    text("body.e-look.theme-vivid", [
      ...vividVars(LOOK_TINT),
      ...pick(vividValues(LOOK_TINT), keys),
      ["--anim-line", VV_INK],
      ["--anim-fill", VV_INK],
      ["--anim-ink", LOOK_TINT],
      // Faint and status text are the ink itself here: a mix toward a saturated tint falls under 4.5:1.
      ["--e-ink-boost", "100%"],
      ["--anim-faint", "var(--theme-text)"],
    ]),
    ...vividPins((tints) => lookBodies("vivid", tints), LOOK_TINT),
    text(`body.e-look.theme-vivid.${GREEN}`, [["--anim-fill", VIVID_GREEN.fill], ["--anim-ink", VIVID_GREEN.ink]], true),
  ];
}

// --- chat names on a vivid page (senderName.ts) ------------------------------------------------------------

/** Per vivid page and sender tint: the name in the companion that reads, or the page's ink with a dot in the sender's color. */
function vividSenderRules(): string[] {
  const { tone, dot } = vividSenderPairs();
  const sel = (pairs: [Tint, Tint][]) => pairs.map(([page, sender]) => `body.e-look.theme-vivid.${page} .e-chat-line__name[data-sender="${sender}"]`);
  const out: string[] = [];
  for (const t of ["light", "deep"] as const) {
    if (tone[t].length) out.push(text(sel(tone[t]), [["color", `var(--e-sender-${t})`]]));
    if (dot[t].length) out.push(text(sel(dot[t]), [["--e-name-dot", `var(--e-sender-${t})`], ["--e-name-dot-display", "inline-block"]]));
  }
  // On pastel every name is black with a dot in the sender's deep companion (so senders stay apart).
  out.push(text("body.e-look.theme-pastel .e-chat-line__name", [["color", "var(--theme-text)"], ["--e-name-dot", "var(--e-sender-deep)"], ["--e-name-dot-display", "inline-block"]]));
  return out;
}

// --- the tints, the look's base, the washes ------------------------------------------------------------

function tintRules(): string[] {
  return TINTS.map((t) => text(`body.${t}`, [["--tint", TINT_COLORS[t]], ["--tint-light", COMPANIONS[t].light], ["--tint-deep", COMPANIONS[t].deep]]));
}

/** The look's tint and the colors it derives for a fill and a line (the rest of `.e-look` stays in dashboard.css). */
function lookBase(): string {
  return text(".e-look", [
    ["--anim-tint", `var(--tint, ${TINT_COLORS[GREEN]})`],
    ["--anim-ink", oklch("var(--anim-tint)", LIGHT.ink)],
    ["--anim-fill", `oklch(from var(--anim-tint) max(l, ${FILL_L}) c h)`],
    ["--anim-line", `oklch(from var(--anim-tint) ${LINE_L.light} c h)`],
  ]);
}

/** The hover / selected wash: light a share of the fill, dark the panel, vivid a share of the ink (charcoal's goes lighter). */
function washRules(): string[] {
  const shell = ".e-dashboard-shell";
  return [
    text(`.e-look ${shell}`, [["--anim-wash", mix("var(--anim-fill)", pct(WASH.light))]]),
    // Light's wash stays on the soft fill, whatever a tint's fill is pinned to.
    text(`.e-look.theme-light ${shell}`, [["--anim-wash", mix(`oklch(from ${LOOK_TINT} max(l, ${FILL_L}) c h)`, pct(WASH.light))]]),
    text(`.e-look.theme-dark ${shell}`, [["--anim-wash", "var(--e-panel)"]]),
    text(`.e-look.theme-vivid ${shell}`, [["--anim-wash", mix("var(--theme-text)", pct(WASH.vivid))]]),
    text(`.e-look.theme-pastel ${shell}`, [["--anim-wash", mix("var(--theme-text)", pct(WASH.vivid))]]),
    text(`.e-look.theme-vivid.tint-charcoal ${shell}`, [["--anim-wash", `color-mix(in srgb, white ${pct(WASH.vividCharcoal)}%, transparent)`]]),
  ];
}

export const GENERATED_HEADER = "/* GENERATED by `npm run build:theme` from src/theme/tokens.ts: do not edit by hand. */";

/** The whole of `theme.generated.css`. */
export function themeCss(): string {
  const kit = [
    text("body.theme-light", pick(NEUTRAL_LIGHT, KIT_KEYS)),
    text("body.theme-dark", pick(NEUTRAL_DARK, KIT_KEYS)),
    ...tintRules(), ...lightKit(), ...pastelKit(), ...darkKit(), ...vividKit(),
  ];
  const look = [
    lookBase(),
    text("body.theme-dark", [["--theme-focused-foreground", DEEP_GREEN.accent]]),
    ...lightLook(), ...pastelLook(), ...darkLook(), ...vividLook(), ...vividSenderRules(), ...washRules(),
  ];
  return [GENERATED_HEADER, "/* The kit's rules (--tint) */", ...kit, "/* The look's rules (--anim-tint) */", ...look].join("\n\n") + "\n";
}
