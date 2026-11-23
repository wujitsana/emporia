/** The "as" picker's options: the agents listed, sorted, and always the one being viewed (an empty or late list never blanks the select). */
export function pickerOptions(ids: string[], current: string | null): string[] {
  const all = [...ids].sort();
  return current && !all.includes(current) ? [current, ...all] : all;
}
