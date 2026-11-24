import { PARAM_PASTEL_CONTROL, type PastelControl } from "./capture";
import { cycleTheme, nextTint, TINT_LABELS, togglePastel, toggleTheme, toggleVivid, type BaseTheme, type Theme } from "./theme/themes.ts";
import { TINT_COLORS, pastelPalette, rgbHex, vividPalette, type Tint } from "./theme/tokens.ts";

/** What each part of the control needs to draw and to act. */
interface Parts {
  theme: Theme;
  last: BaseTheme;
  lastWord: string;
  tint: Tint;
  onTheme: (t: Theme) => void;
  vivid: boolean;
  pastel: boolean;
  tintColor: string;
  inkColor: string;
  pastelColor: string;
}

const modeWord = (t: Theme) => t.replace("theme-", "");

function VividSwitch({ theme, last, lastWord, onTheme, vivid, tintColor, inkColor }: Parts) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={vivid}
      className="e-switch e-theme-duo__btn"
      data-on={vivid ? "true" : "false"}
      // On vivid the page is the tint, so the track's outline is the ink there (a tint outline would vanish).
      style={{ color: vivid ? inkColor : tintColor, background: vivid ? tintColor : "transparent" }}
      onClick={() => onTheme(toggleVivid(theme, last))}
      title={vivid ? `vivid on (click for ${lastWord})` : "vivid off (click for vivid)"}
      aria-label={vivid ? `Vivid: on, switch to ${lastWord}` : "Vivid: off, switch on"}
    >
      <span className="e-switch__knob" aria-hidden style={{ background: vivid ? inkColor : tintColor }} />
    </button>
  );
}

/** The pastel toggle: the same title and label wording in every option. */
function pastelWords({ pastel, lastWord }: Parts) {
  return {
    title: pastel ? `pastel on (click for ${lastWord})` : "pastel off (click for pastel)",
    label: pastel ? `Pastel: on, switch to ${lastWord}` : "Pastel: off, switch on",
  };
}

// --- option 1: a small circle under the vivid switch, in a column whose top row is reserved --------------

function PastelUnderSwitch(p: Parts) {
  const { title, label } = pastelWords(p);
  return (
    // Three grid rows: top (reserved for a later circle: no element, height 0), the vivid switch, the pastel circle.
    <div className="e-theme-duo__stack">
      <VividSwitch {...p} />
      <button
        type="button"
        className="e-theme-circle e-theme-circle--pastel e-theme-duo__btn"
        data-on={p.pastel ? "true" : "false"}
        style={{ background: p.pastelColor }}
        onClick={() => p.onTheme(togglePastel(p.theme, p.last))}
        title={title}
        aria-label={label}
        aria-pressed={p.pastel}
      />
    </div>
  );
}

// --- option 2: the switch has three stops: off, vivid, pastel -----------------------------------------------

function ThreeWaySwitch(p: Parts) {
  const { theme, last, lastWord, onTheme, vivid, pastel } = p;
  const stops = [
    { id: "off", on: !vivid && !pastel, go: last, title: `${lastWord} (vivid and pastel off)`, label: `Vivid and pastel: off (${lastWord})` },
    { id: "vivid", on: vivid, go: toggleVivid(theme, last), title: vivid ? `vivid on (click for ${lastWord})` : "vivid off (click for vivid)",
      label: vivid ? `Vivid: on, switch to ${lastWord}` : "Vivid: off, switch on" },
    { id: "pastel", on: pastel, go: togglePastel(theme, last), ...pastelWords(p) },
  ];
  const at = stops.findIndex((s) => s.on);
  return (
    <div role="radiogroup" aria-label="Vivid or pastel" className="e-switch3 e-theme-duo__btn" data-stop={at}
      style={{ color: vivid ? p.inkColor : p.tintColor, background: vivid ? p.tintColor : "transparent" }}>
      <span className="e-switch__knob" aria-hidden style={{ background: vivid ? p.inkColor : pastel ? p.pastelColor : p.tintColor }} />
      {stops.map((s) => (
        <button key={s.id} type="button" role="radio" aria-checked={s.on} className="e-switch3__stop" title={s.title} aria-label={s.label}
          onClick={() => onTheme(s.go)} />
      ))}
    </div>
  );
}

// --- option 3: the mode circle cycles light, pastel, dark ---------------------------------------------------

function ModeCycleCircle(p: Parts) {
  const to = cycleTheme(p.theme, p.last);
  const word = modeWord(to);
  return (
    <button
      type="button"
      className="e-theme-circle e-theme-circle--mode e-theme-duo__btn"
      data-mode={to}
      style={to === "theme-pastel" ? { background: p.pastelColor } : undefined}
      onClick={() => p.onTheme(to)}
      title={`switch to ${word}`}
      aria-label={`Theme: switch to ${word}`}
    />
  );
}

// --- option 4: a ring around the accent circle toggles pastel, the dot still cycles the tint --------------

function AccentRing(p: Parts & { onTint: (t: Tint) => void }) {
  const { title, label } = pastelWords(p);
  return (
    <span className="e-theme-ringed">
      <button
        type="button"
        className="e-theme-ringed__ring"
        data-on={p.pastel ? "true" : "false"}
        onClick={() => p.onTheme(togglePastel(p.theme, p.last))}
        title={title}
        aria-label={label}
        aria-pressed={p.pastel}
      />
      <AccentDot {...p} />
    </span>
  );
}

function AccentDot({ tint, onTint }: Pick<Parts, "tint"> & { onTint: (t: Tint) => void }) {
  return (
    <button
      type="button"
      className="e-theme-circle e-theme-circle--accent e-theme-duo__btn"
      style={{ background: TINT_COLORS[tint] }}
      onClick={() => onTint(nextTint(tint))}
      title={`accent: ${TINT_LABELS[tint]} (click for the next)`}
      aria-label={`Accent color: ${TINT_LABELS[tint]}, click to cycle`}
    />
  );
}

export function ThemePanelBody({
  theme,
  base,
  tint,
  onTheme,
  onTint,
  pastelControl = PARAM_PASTEL_CONTROL,
}: {
  theme: Theme;
  /** The last of light / dark (what turning vivid or pastel off returns to); light when not given. */
  base?: BaseTheme;
  tint: Tint;
  onTheme: (t: Theme) => void;
  onTint: (t: Tint) => void;
  compact?: boolean;
  /** Which control turns pastel on (`?pastelControl=`, see capture.ts). */
  pastelControl?: PastelControl;
}) {
  const last: BaseTheme = base ?? (theme === "theme-dark" ? "theme-dark" : "theme-light");
  const vivid = theme === "theme-vivid";
  const pastel = theme === "theme-pastel";
  const parts: Parts = {
    theme, last, lastWord: last === "theme-dark" ? "dark" : "light", tint, onTheme, vivid, pastel,
    tintColor: TINT_COLORS[tint],
    inkColor: rgbHex(vividPalette(tint).text),
    // The pastel circle is the tint's pastel fill (its light companion), ringed in the page's ink.
    pastelColor: rgbHex(pastelPalette(tint).fill),
  };
  // The mode circle shows where a click goes: the opposite of the current mode (from vivid or pastel, of the last light / dark).
  const mode: BaseTheme = vivid || pastel ? last : (theme as BaseTheme);
  const target: BaseTheme = mode === "theme-dark" ? "theme-light" : "theme-dark";
  const targetWord = modeWord(target);
  return (
    <div className="e-theme-duo" role="group" aria-label="Theme">
      {pastelControl === 3 ? <ModeCycleCircle {...parts} /> : (
        <button
          type="button"
          className="e-theme-circle e-theme-circle--mode e-theme-duo__btn"
          data-mode={target}
          onClick={() => onTheme(toggleTheme(theme, last))}
          title={`switch to ${targetWord}`}
          aria-label={`Theme: switch to ${targetWord}`}
        />
      )}
      <span className="e-theme-duo__rule" aria-hidden />
      {pastelControl === 1 ? <PastelUnderSwitch {...parts} /> : pastelControl === 2 ? <ThreeWaySwitch {...parts} /> : <VividSwitch {...parts} />}
      <span className="e-theme-duo__rule" aria-hidden />
      {pastelControl === 4 ? <AccentRing {...parts} onTint={onTint} /> : <AccentDot tint={tint} onTint={onTint} />}
    </div>
  );
}

/** Header / mobile: same control, no popover. */
export function ThemeCompact(props: {
  theme: Theme;
  base?: BaseTheme;
  tint: Tint;
  onTheme: (t: Theme) => void;
  onTint: (t: Tint) => void;
  pastelControl?: PastelControl;
}) {
  return (
    <div className="e-theme-compact e-theme-compact--inline">
      <ThemePanelBody {...props} />
    </div>
  );
}
