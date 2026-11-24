import type { KeyboardEvent } from "react";

/** What makes a stream row clickable: the whole row opens `open`, unless a text selection is being made. */
export function rowOpen(open: (() => void) | undefined) {
  if (!open) return {};
  return {
    tabIndex: 0,
    onClick: (e: { stopPropagation(): void }) => {
      if ((window.getSelection?.()?.toString() ?? "") !== "") return;
      e.stopPropagation();
      open();
    },
    onKeyDown: (e: KeyboardEvent<HTMLElement>) => { if (e.key === "Enter" && e.target === e.currentTarget) open(); },
  };
}
