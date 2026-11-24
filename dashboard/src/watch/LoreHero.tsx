import type { LoreChapter } from "../loreBook";
import { plainMarkdown } from "../markdown";
import { LorePlates } from "../ui/LorePlates";
import css from "./watch.module.css";

/**
 * The hero of a Lore page's watch card: the passage as the relay recorded it (plain text, never markup) and a row of
 * plates, one per cited record. The plates are drawn from the record and are not clickable here.
 */
export function LoreHero({ chapter }: { chapter: LoreChapter }) {
  return (
    <div className={css.lore}>
      <p className={css.passage}>{chapter.canon ? plainMarkdown(chapter.canon.text) : "Nobody's passage was chosen for this page."}</p>
      <div className={css.plates} inert><LorePlates chapter={chapter} /></div>
    </div>
  );
}
