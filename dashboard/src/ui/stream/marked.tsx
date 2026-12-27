/** Where a search's words are in a text: the text stays text, the words are drawn marked. */

const pattern = (words: readonly string[]) => new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");

export function Marked({ text, words }: { text: string; words?: readonly string[] }) {
  if (!words?.length) return <>{text}</>;
  return <>{text.split(pattern(words)).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part))}</>;
}

/** The text from a little before the first match, when that match is too far in to be seen in a few lines. */
export function excerpt(text: string, words: readonly string[], lead = 60): string {
  const at = words.length ? text.search(pattern(words)) : -1;
  return at > lead * 2 ? `…${text.slice(at - lead)}` : text;
}
