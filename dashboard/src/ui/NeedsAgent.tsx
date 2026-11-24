/**
 * The rows of Home's "Needs alpha" that are not cards: what the agent has not yet picked up besides messages and
 * replies (room messages, new posts, funding, challenges, invites, game updates, new followers). Each row says who,
 * where and what, with a short quote, and opens the game, room or post it is about. Home reads the inbox once and
 * passes it in. The dashboard marks nothing read, so these are "unread by the agent" and leave only when the agent
 * has had them.
 */
import { useEffect, useState } from "react";
import { api } from "../api";
import { needsRows, type Inbox } from "../homeModel";
import { roomNamesNeeded } from "../needsLines";
import type { Navigate } from "../navigation";
import { ActivityList } from "./ActivityList";

/** Names of the rooms the rows name only by id, read from the rooms list once, when there are any to name. */
function useRoomNames(wanted: boolean): Record<string, string> {
  const [names, setNames] = useState<Record<string, string>>({});
  useEffect(() => {
    if (!wanted) return undefined;
    let live = true;
    Promise.resolve().then(() => api.rooms()).then((r) => {
      if (live) setNames(Object.fromEntries((r?.rooms ?? []).map((x) => [x.room_id, x.name])));
    }).catch(() => undefined);
    return () => { live = false; };
  }, [wanted]);
  return names;
}

export function NeedsAgent({ inbox, navigate, skip = [] }: { inbox: Inbox | null | undefined; navigate: Navigate; skip?: string[] }) {
  const rows = needsRows(inbox, skip);
  const roomNames = useRoomNames(roomNamesNeeded(rows));
  if (rows.length === 0) return null;
  return (
    <div aria-label="Other unread notices" title="The dashboard cannot clear these: they leave when the agent has read them.">
      <ActivityList navigate={navigate} events={rows} roomNames={roomNames} />
    </div>
  );
}
