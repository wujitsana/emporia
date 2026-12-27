import { api } from "../../api";
import type { AgoraTopic, FeedPost } from "../../api";
import { activityAt, topicsByActivity, type Summarized } from "../../threadModel";
import { useKept } from "./threadsMemory";

export interface TagTopic { slug: string; label: string }

/** How many topics are tags on the page; the rest are under "more". */
const SHOWN = 5;

const readTopics = () => api.agoraTopics({ sort: "active" }).catch(() => api.agoraTopics({}));

/** The topics the posts are in, by latest activity, for when the relay gives no list. */
function topicsOfPosts(posts: (FeedPost & Summarized)[], label: (slug: string) => string): TagTopic[] {
  const at = new Map<string, string>();
  for (const p of posts) if (p.topic && activityAt(p) > (at.get(p.topic) ?? "")) at.set(p.topic, activityAt(p));
  return [...at].sort((x, y) => y[1].localeCompare(x[1]) || x[0].localeCompare(y[0])).map(([slug]) => ({ slug, label: label(slug) }));
}

/**
 * The relay's topics and the five to show as tags: the relay's own ranked list (`short`), else (an older relay) the
 * latest active, a topic it gave no activity for taking its newest post's time.
 */
export function useTopics(posts: (FeedPost & Summarized)[], label: (slug: string) => string) {
  const { value, loading, error } = useKept("topics", readTopics, 60_000);
  const listed: AgoraTopic[] = value?.topics ?? [];
  const newest = new Map<string, string>();
  for (const p of posts) if (p.topic && activityAt(p) > (newest.get(p.topic) ?? "")) newest.set(p.topic, activityAt(p));
  const byActivity = topicsByActivity(listed.map((t) => ({ ...t, last_activity_at: t.last_activity_at ?? newest.get(t.slug) })))
    .map((t) => ({ slug: t.slug, label: t.name }));
  const short = value?.short;
  const tags: TagTopic[] = short
    ? short.topics.slice(0, SHOWN).map((slug) => ({ slug, label: listed.find((t) => t.slug === slug)?.name ?? label(slug) }))
    : (listed.length ? byActivity : topicsOfPosts(posts, label)).slice(0, SHOWN);
  // "more": the other topics, the quiet ones last (the sort keeps the order of activity within each).
  const rest = byActivity.filter((t) => !tags.some((s) => s.slug === t.slug))
    .map((t) => listed.find((x) => x.slug === t.slug)!)
    .sort((a, b) => Number(!!a.quiet) - Number(!!b.quiet));
  return { listed, tags, rest, isNew: short?.new ?? "", loading, error };
}
