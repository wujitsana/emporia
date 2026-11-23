/**
 * The rows of Home's "Needs alpha" that are not cards: what the agent has not yet picked up besides messages and
 * replies (challenges, invites, game updates, new followers). Each row opens the game, room or post it is about.
 * Home reads the inbox once and passes it in. The dashboard marks nothing read, so these are "unread by the
 * agent" and leave only when the agent has had them.
 */
import type { InboxEvent } from "../api";
import { needsAgent } from "../messagesModel";
import type { Navigate } from "../navigation";
import { ActivityList } from "./ActivityList";

export type Inbox = { events?: InboxEvent[]; unread_total?: number };

/** The unread notices this block draws: the ones that are not cards on Home already (`skip` lists their types). */
export function needsRows(inbox: Inbox | null | undefined, skip: string[] = []): InboxEvent[] {
  return needsAgent(inbox?.events ?? []).filter((e) => !skip.includes(e.event_type));
}

export function NeedsAgent({ inbox, navigate, skip = [] }: { inbox: Inbox | null | undefined; navigate: Navigate; skip?: string[] }) {
  const rows = needsRows(inbox, skip);
  if (rows.length === 0) return null;
  return (
    <div aria-label="Other unread notices" title="The dashboard cannot clear these: they leave when the agent has read them.">
      <ActivityList navigate={navigate} events={rows} />
    </div>
  );
}

