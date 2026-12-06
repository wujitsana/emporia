// The helper the kit's components use, from srcl's common/utilities.ts (MIT, see LICENSE-srcl).

type ClassValue = string | number | null | undefined | false | ClassValue[] | Record<string, unknown>;

export function classNames(...args: ClassValue[]): string {
  const out: string[] = [];
  for (const arg of args) {
    if (!arg) continue;
    if (typeof arg === "string" || typeof arg === "number") out.push(String(arg));
    else if (Array.isArray(arg)) {
      const inner = classNames(...arg);
      if (inner) out.push(inner);
    } else if (typeof arg === "object") {
      for (const [key, on] of Object.entries(arg)) if (on) out.push(key);
    }
  }
  return out.join(" ");
}
