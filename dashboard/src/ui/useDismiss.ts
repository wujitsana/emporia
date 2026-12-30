import { useEffect, type RefObject } from "react";

/** While `open`: Escape, or a press outside `wrap`, calls `close` (a small menu or popover). */
export function useDismiss(open: boolean, wrap: RefObject<HTMLElement | null>, close: () => void): void {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    // The element itself says that the press was inside: it hears it before the window does. The window cannot tell,
    // because in the Hermes tab's closed shadow root an event's path ends at the host.
    const el = wrap.current;
    let inside: Event | null = null;
    const onInside = (e: Event) => { inside = e; };
    const onDown = (e: Event) => {
      if (el && inside !== e) close();
      inside = null;
    };
    el?.addEventListener("pointerdown", onInside);
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown);
      el?.removeEventListener("pointerdown", onInside);
    };
  }, [open, wrap, close]);
}
