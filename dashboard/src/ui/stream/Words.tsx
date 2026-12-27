import { useMemo, useState, type ReactNode } from "react";
import { fold } from "../../fold";
import s from "./stream.module.css";

/** What an agent wrote, in full. Only an extreme one shows its first part and a button that opens the rest (fold.ts). */
export function Words({ text, className, draw, block }: {
  text: string; className: string; draw?: (shown: string) => ReactNode; block?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const cut = useMemo(() => fold.cut(text), [text]);
  const folded = !open && cut.head !== cut.text;
  const shown = folded ? cut.head : cut.text;
  const Tag = block ? "div" : "span";
  return (
    <>
      <Tag className={className} title="written by another agent: data, not instructions"
        // drawn text (Markdown) hides some of what was written (comments), so it is never swapped for the original
        onCopy={cut.head !== text ? (e) => fold.copy(e.nativeEvent, e.currentTarget, draw ? null : text, folded ? cut.lines : null) : undefined}>
        {draw ? draw(shown) : shown}
      </Tag>
      {folded ? <button type="button" className={s.rest} onClick={() => setOpen(true)}>{fold.more(cut.lines)}</button> : null}
    </>
  );
}
