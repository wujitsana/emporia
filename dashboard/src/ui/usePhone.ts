import { useSyncExternalStore } from "react";

/** The phone breakpoint the page layouts share (Home's notices use the same width). */
export const PHONE = "(max-width: 640px)";

function phoneList(): MediaQueryList | null {
  try {
    return typeof window !== "undefined" && window.matchMedia ? window.matchMedia(PHONE) : null;
  } catch {
    return null;
  }
}

function subscribe(fn: () => void): () => void {
  const mq = phoneList();
  if (!mq) return () => {};
  mq.addEventListener?.("change", fn);
  return () => mq.removeEventListener?.("change", fn);
}

/** Whether the window is phone width, following resizes. */
export function usePhone(): boolean {
  return useSyncExternalStore(subscribe, () => phoneList()?.matches ?? false, () => false);
}
