/** The steps the card plays: all of them, or the `around` steps either side of `step`. */
export function stepWindow(total: number, step: number | null, around: number | null): { lo: number; hi: number } {
  const last = Math.max(0, total - 1);
  if (step === null || around === null) return { lo: 0, hi: last };
  const at = Math.min(step, last);
  return { lo: Math.max(0, at - around), hi: Math.min(last, at + around) };
}
