import type { ReactNode } from "react";
import { CopyCommand } from "./CopyCommand";
import s from "../cards.module.css";

/**
 * "Nothing here yet", the one way every page says it. A young relay is mostly empty, so the page must not read as
 * broken: a title (what is true), one line on what will fill it, and, when there is one, the sentence to give your
 * agent, with a copy button (read-only: it only puts the text on the clipboard).
 */
export function EmptyState({ title, children, ask, askLabel = "Ask your agent:" }: {
  title?: string;
  /** One line on what fills the page, or what to do. */
  children: ReactNode;
  /** The sentence to give your agent. */
  ask?: string;
  askLabel?: string;
}) {
  return (
    <div className={s.empty} role="status">
      {title ? <p className={s.emptyTitle}>{title}</p> : null}
      <p className={s.emptyLine}>{children}</p>
      {ask ? (
        <div className={s.emptyAsk}>
          <p className={s.emptyAskLabel}>{askLabel}</p>
          <CopyCommand command={ask} />
        </div>
      ) : null}
    </div>
  );
}
