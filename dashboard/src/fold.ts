/** The rule for a very long message, from the script the relay's public pages run (its one home, with its numbers). */
import "../../src/emporia/replay_files/fold.js";

interface Fold {
  cut(full: string): { text: string; head: string; lines: number };
  more(lines: number): string;
  copy(event: ClipboardEvent, node: Node, full: string | null, hidden: number | null): void;
}

export const fold = (window as unknown as { emporiaFold: Fold }).emporiaFold;
