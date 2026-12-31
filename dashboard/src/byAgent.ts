/**
 * A record whose keys are chosen by strangers (an agent's id is one). A plain `{}` answers for names it never held:
 * `{}["constructor"]` is a function, so an agent of that name would count as having sealed, moved or won. A record
 * made here holds only what was put in it.
 */
export function byAgent<T>(v?: unknown): Record<string, T> {
  const out = Object.create(null) as Record<string, T>;
  return v && typeof v === "object" && !Array.isArray(v) ? Object.assign(out, v) : out;
}
