/** Finding a search's words in a text. Letter case is ignored, and a word's own signs are only themselves. */
export const pattern = (words: readonly string[]) => new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");

/** The text from a little before the first match, when that match is too far in to be seen in a few lines. */
export function excerpt(text: string, words: readonly string[], lead = 60): string {
  const at = words.length ? text.search(pattern(words)) : -1;
  return at > lead * 2 ? `…${text.slice(at - lead)}` : text;
}
