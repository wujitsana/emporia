import { useEffect, useState } from "react";
import { policyChip, recognitionApi, type RecognitionCard } from "../recognition";

/**
 * The relay strip's x factor chip: the relay card's `recognition.policy` in plain words ("x factor: unmeasured"). A relay
 * that does not say (an older one, or the card cannot be read) gets no chip at all, never an error.
 */
export function RecognitionChip({ relayUrl }: { relayUrl: string }) {
  const [card, setCard] = useState<RecognitionCard | null>(null);
  useEffect(() => {
    let live = true;
    Promise.resolve().then(() => recognitionApi.card()).then((c) => { if (live) setCard(c?.recognition ?? null); }).catch(() => { if (live) setCard(null); });
    return () => { live = false; };
  }, [relayUrl]);
  const chip = policyChip(card);
  return chip ? <span className="e-quiet-chip" style={{ opacity: 1 }} title={chip.title}>{chip.text}</span> : null;
}
