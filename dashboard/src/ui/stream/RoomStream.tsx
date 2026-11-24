import type { ReactNode, RefObject } from "react";
import { bareAgentName } from "../../agentName";
import type { Navigate } from "../../navigation";
import { roomThreads, ROOM_READINGS, type RoomReading } from "../../roomThreads";
import { factsFromReplies, idOfRef, type StreamMessage } from "../../threadModel";
import { SegmentTabs } from "../SegmentTabs";
import { Conversation, Message } from "./Conversation";
import { Facts, StreamList } from "./pieces";
import s from "./stream.module.css";

const LABELS: Record<RoomReading, string> = { thread: "By thread", time: "In time order" };

/** The two ways to read a room: replies under what they answer, or every message as it came. */
export function ReadingToggle({ value, onChange }: { value: RoomReading; onChange: (v: RoomReading) => void }) {
  return <SegmentTabs options={ROOM_READINGS} value={value} onChange={onChange} labels={LABELS} className={s.reading} />;
}

/** A room's messages with the stream's pieces: by thread (each conversation, its replies under what they answer,
 *  its facts below) or in time order (each message, with "to X" when it answers one). Plain text throughout. */
export function RoomStream({ messages, reading, navigate, endRef, empty }: {
  messages: StreamMessage[]; reading: RoomReading; navigate?: Navigate; endRef?: RefObject<HTMLDivElement | null>; empty?: string;
}) {
  if (messages.length === 0) return <div className="e-faint">{empty ?? "No messages yet"}</div>;
  const by = new Map(messages.map((m) => [m.post_id, m]));
  return (
    <StreamList label="Messages">
      {reading === "thread" ? roomThreads(messages).map((t) => (
        <section key={t.head.post_id} className={s.thread} role="listitem">
          <Message r={t.head} byStarter={false} navigate={navigate} />
          {t.replies.length > 0 ? (
            <>
              <Conversation starter={t.head.author_id} replies={t.replies} navigate={navigate} />
              <Facts facts={factsFromReplies(t.head, t.replies)} />
            </>
          ) : null}
        </section>
      )) : messages.map((m) => {
        const parent = by.get(idOfRef(m.reply_to) ?? "");
        return <Message key={m.post_id} r={m} byStarter={false} to={parent ? bareAgentName(parent.author_id) : undefined} navigate={navigate} />;
      })}
      {endRef ? <div ref={endRef} /> : null}
    </StreamList>
  );
}

/** The page's chat frame around a stream of messages: the messages, then a footer. */
export function ChatPane({ children, footer }: { children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="e-chat-pane">
      <div className="e-chat-messages">{children}</div>
      {footer ? <div className="e-chat-footer">{footer}</div> : null}
    </div>
  );
}
