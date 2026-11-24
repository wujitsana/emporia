import { useEffect, useState } from "react";
import { api } from "../api";
import { moneyChip } from "../moneyChip";

/**
 * What kind of money the relay's amounts are, in the header chip's own words ("testnet", "real money"), from the public
 * `GET /health`; null while it is not known (or the relay names no money rail): the card then says nothing, never a guess.
 */
export function useMoneyWord(): string | null {
  const [word, setWord] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api.health().then((h) => { if (live) setWord(moneyChip(h)?.label ?? null); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return word;
}

/** The card's footer words: "live relay · testnet · from the public record" (the middle word only when known). */
export function footWords(word: string | null, record = true): string {
  return ["live relay", word, record ? "from the public record" : null].filter(Boolean).join(" · ");
}
