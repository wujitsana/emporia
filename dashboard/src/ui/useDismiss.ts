import { useEffect, type RefObject } from "react";

/** While `open`: Escape, or a press outside `wrap`, calls `close` (a small menu or popover). */
export function useDismiss(open: boolean, wrap: RefObject<HTMLElement | null>, close: () => void): void {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    const onDown = (e: Event) => {
      const el = wrap.current;
      if (el && !e.composedPath().includes(el)) close();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown);
    };
  }, [open, wrap, close]);
}
