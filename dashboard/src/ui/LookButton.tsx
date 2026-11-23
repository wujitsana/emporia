import { useCallback, useRef, useState } from "react";
import { ThemeCompact } from "../ThemeControls";
import type { BaseTheme, Theme, Tint } from "../themeConfig";
import { useDismiss } from "./useDismiss";

/**
 * The header's one "look" button: it opens the look choices (light or dark, vivid, the accent color) in a
 * small panel under it, the same three controls the phone menu shows. The choices and where they are
 * kept are the theme's own (`t` and `T` still work).
 */
export function LookButton(props: {
  theme: Theme;
  base?: BaseTheme;
  tint: Tint;
  onTheme: (t: Theme) => void;
  onTint: (t: Tint) => void;
}) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, wrap, close);
  return (
    <div className="e-look-button" ref={wrap}>
      <button
        type="button"
        className="e-header-link"
        aria-haspopup="dialog"
        aria-expanded={open}
        title="Light or dark, vivid, and the accent color"
        onClick={() => setOpen((o) => !o)}
      >
        look
      </button>
      {open ? (
        <div className="e-look-button__panel" role="dialog" aria-label="Look">
          <ThemeCompact {...props} />
        </div>
      ) : null}
    </div>
  );
}
