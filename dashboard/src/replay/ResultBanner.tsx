import type { ReactNode } from "react";
import { endText, type EndResult } from "./endText";

type Book = Record<string, string> | undefined;

export type { EndResult };

/** The one verdict line of every replay. `live` marks the line a screen reader announces when it changes. */
export function Verdict({ children, live = true }: { children: ReactNode; live?: boolean }) {
  return <p className="e-arena-verdict" role={live ? "status" : undefined}>{children}</p>;
}

/** The result of a finished game; nothing before it ends. */
export function ResultBanner({ result, book }: { result: EndResult | null; book: Book }) {
  return result === null ? null : <Verdict>{endText(result, book)}</Verdict>;
}
