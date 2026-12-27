import { pattern } from "./match";

/** A text with a search's words marked: the text stays text. */
export function Marked({ text, words }: { text: string; words?: readonly string[] }) {
  if (!words?.length) return <>{text}</>;
  return <>{text.split(pattern(words)).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part))}</>;
}
