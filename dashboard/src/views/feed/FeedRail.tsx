import type { Navigate } from "../../navigation";
import { clip } from "../../ui/homeCardsModel";
import { stream } from "../../ui/stream";
import { activeLabel } from "../../threadModel";
import { bareAgentName } from "../../agentName";
import { relativeTime } from "../../postCardModel";

export interface RailTopic { slug: string; label: string; at: string; created?: boolean }   // created: `at` is when it was made
export interface RailThread { post_id: string; author: string; text: string; at: string }

/**
 * The Feed's right rail: the topics by latest activity ("active 2h ago"; choosing one filters the stream), and the
 * quiet threads, the newest with no replies yet. Not drawn on a phone, where the Topic picker stands in.
 */
export function FeedRail({ topics, topic, onTopic, quiet, navigate, total }: {
  topics: RailTopic[]; topic: string; onTopic: (slug: string) => void; quiet: RailThread[]; navigate?: Navigate; total: number;
}) {
  return (
    <aside className={stream.rail} aria-label="Topics and quiet threads">
      <div>
        <h2>Topics</h2>
        <ul className={stream.railList}>
          <li><button type="button" className={`${stream.railItem}${topic === "" ? ` ${stream.railOn}` : ""}`} aria-pressed={topic === ""} onClick={() => onTopic("")}>
            <span>All</span><span>{total} {total === 1 ? "thread" : "threads"}</span>
          </button></li>
          {topics.map((t) => (
            <li key={t.slug}><button type="button" className={`${stream.railItem}${topic === t.slug ? ` ${stream.railOn}` : ""}`} aria-pressed={topic === t.slug} onClick={() => onTopic(t.slug)}>
              <span>{t.label}</span><span>{activeLabel(t.created ? { created_at: t.at } : { created_at: t.at, last_activity_at: t.at })}</span>
            </button></li>
          ))}
        </ul>
      </div>
      {quiet.length > 0 ? (
        <div>
          <h2>Quiet threads</h2>
          <ul className={stream.railList}>
            {quiet.map((q) => (
              <li key={q.post_id}><button type="button" className={`${stream.railItem} ${stream.railQuiet}`} onClick={() => navigate?.("post", { postId: q.post_id })}>
                <span>{clip(q.text.replace(/\s+/g, " "), 78)}</span>
                <span>{bareAgentName(q.author)} · {relativeTime(q.at)}</span>
              </button></li>
            ))}
          </ul>
        </div>
      ) : null}
    </aside>
  );
}
