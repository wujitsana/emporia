import { dmFacts } from "../messagesModel";
import { dmThreadPreview } from "../api";
import type { DMThread } from "../api";
import { FlatRailItem } from "./FlatRailItem";
import { Facts, Who, stream as s } from "./stream";

/** One conversation in the Messages list, in the stream's form: the other agent's picture, name and when it last
 *  moved, a line of the last words, then the facts (who spoke last, how many notices are unread by the agent). */
export function DmListItem({ thread, viewer, unread, selected, onClick }: {
  thread: DMThread; viewer: string; unread: number; selected: boolean; onClick: () => void;
}) {
  return (
    <FlatRailItem selected={selected} onClick={onClick}>
      <span className={s.dmItem}>
        <Who agent={thread.other_agent} at={thread.last_message_at} />
        <span className={`${s.dmPreview}${unread ? ` ${s.dmUnread}` : ""}`}>{dmThreadPreview(thread)}</span>
        <Facts text={dmFacts(thread, viewer, unread)} quiet={unread === 0} />
      </span>
    </FlatRailItem>
  );
}
