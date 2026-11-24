import { useRef, type KeyboardEvent } from "react";
import { nextTint, TINT_LABELS, togglePastel, toggleTheme, toggleVivid, type BaseTheme, type Theme } from "./theme/themes.ts";
import { TINT_COLORS, pastelPalette, rgbHex, vividPalette, type Tint } from "./theme/tokens.ts";

/**
 * The header's control: mode circle | a three-way switch (off, vivid, pastel) | accent circle.
 *
 * The switch is a radio group: one stop is on, Tab reaches the one that is on, the arrow keys (and Home / End) move
 * and choose, Enter and Space choose the focused stop. Off returns to the last of light / dark, as vivid and pastel
 * always did. On a phone each stop is a 44px target (dashboard.css).
 */
function ThreeWaySwitch({ theme, last, tint, onTheme }: { theme: Theme; last: BaseTheme; tint: Tint; onTheme: (t: Theme) => void }) {
  const group = useRef<HTMLDivElement>(null);
  const vivid = theme === "theme-vivid";
  const pastel = theme === "theme-pastel";
  const lastWord = last === "theme-dark" ? "dark" : "light";
  const tintColor = TINT_COLORS[tint];
  const inkColor = rgbHex(vividPalette(tint).text);
  const pastelColor = rgbHex(pastelPalette(tint).fill);
  const stops = [
    { id: "off", on: !vivid && !pastel, go: last, label: `Off (${lastWord})`, title: `${lastWord} (vivid and pastel off)` },
    { id: "vivid", on: vivid, go: toggleVivid(theme, last), label: "Vivid", title: vivid ? `vivid on (click for ${lastWord})` : "vivid off (click for vivid)" },
    { id: "pastel", on: pastel, go: togglePastel(theme, last), label: "Pastel", title: pastel ? `pastel on (click for ${lastWord})` : "pastel off (click for pastel)" },
  ];
  const at = stops.findIndex((s) => s.on);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    const to = e.key === "Home" ? 0 : e.key === "End" ? stops.length - 1 : step ? (at + step + stops.length) % stops.length : -1;
    if (to < 0) return;
    e.preventDefault();
    onTheme(stops[to].go);
    group.current?.querySelectorAll<HTMLButtonElement>("button")[to]?.focus();
  };

  // On vivid the page is the tint, so the track's outline is the ink there (a tint outline would vanish).
  return (
    <div ref={group} role="radiogroup" aria-label="Vivid or pastel" className="e-switch3 e-theme-duo__btn" data-stop={at} onKeyDown={onKeyDown}>
      {/* The knob lives in the track, so it stays inside it whatever size the stops around it are. */}
      <span className="e-switch3__track" aria-hidden style={{ color: vivid ? inkColor : tintColor, background: vivid ? tintColor : "transparent" }}>
        <span className="e-switch__knob" style={{ background: vivid ? inkColor : pastel ? pastelColor : tintColor }} />
      </span>
      {stops.map((s) => (
        <button key={s.id} type="button" role="radio" aria-checked={s.on} tabIndex={s.on ? 0 : -1} className="e-switch3__stop"
          title={s.title} aria-label={s.label} onClick={() => onTheme(s.go)} />
      ))}
    </div>
  );
}

function AccentDot({ tint, onTint }: { tint: Tint; onTint: (t: Tint) => void }) {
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
}: {
  theme: Theme;
  /** The last of light / dark (what turning vivid or pastel off returns to); light when not given. */
  base?: BaseTheme;
  tint: Tint;
  onTheme: (t: Theme) => void;
  onTint: (t: Tint) => void;
  compact?: boolean;
}) {
  const last: BaseTheme = base ?? (theme === "theme-dark" ? "theme-dark" : "theme-light");
  // The mode circle shows where a click goes: the opposite of the current mode (from vivid or pastel, of the last light / dark).
  const mode: BaseTheme = theme === "theme-vivid" || theme === "theme-pastel" ? last : (theme as BaseTheme);
  const target: BaseTheme = mode === "theme-dark" ? "theme-light" : "theme-dark";
  const targetWord = target === "theme-dark" ? "dark" : "light";
  return (
    <div className="e-theme-duo" role="group" aria-label="Theme">
      <button
        type="button"
        className="e-theme-circle e-theme-circle--mode e-theme-duo__btn"
        data-mode={target}
        onClick={() => onTheme(toggleTheme(theme, last))}
        title={`switch to ${targetWord}`}
        aria-label={`Theme: switch to ${targetWord}`}
      />
      <span className="e-theme-duo__rule" aria-hidden />
      <ThreeWaySwitch theme={theme} last={last} tint={tint} onTheme={onTheme} />
      <span className="e-theme-duo__rule" aria-hidden />
      <AccentDot tint={tint} onTint={onTint} />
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
}) {
  return (
    <div className="e-theme-compact e-theme-compact--inline">
      <ThemePanelBody {...props} />
    </div>
  );
}
