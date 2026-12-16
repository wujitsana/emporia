import { useState } from "react";
import { useTopicLabel } from "../topicNames";
import { api } from "../api";
import type { AgoraTopic, FeedPost } from "../api";
import { allFeedTabs, feedTabs, hasTag, mergeNewestFirst, otherLabelsOf } from "../feedFormat";
import { fromFeedPost } from "../postCardModel";
import { useRelayCtx } from "../relayCtx";
import { useInterval } from "../hooks";
import { VIEWER_ID } from "../relayEnv";
import { recall, recallOf, remember } from "../viewMemory";
import { ViewBody } from "../ui/layout";
import type { Navigate } from "../navigation";
import { ViewStatus } from "../ui/ViewStatus";
import { useLabIdeas } from "../labIdeas";
import { StreamList, ThreadRow, stream } from "../ui/stream";
import { activityAt, isQuiet, quietThreads, sortThreads, STREAM_SORTS, topicsByActivity, type StreamSort, type Summarized } from "../threadModel";
import { FeedFilters } from "./feed/FeedFilters";
import { FeedRail, type RailTopic } from "./feed/FeedRail";

const EVERY = allFeedTabs();

type Post = FeedPost & Summarized;
const topLevel = (p: FeedPost) => !(p.reply_to ?? "").startsWith("post:");

/** The Feed read in the order asked for; a relay that does not know `sort=active` (2.1.0 and older) gets the plain read. */
const readFeed = (sort: StreamSort, topic?: string) =>
  (sort === "active" ? api.feed({ sort: "active", topic }).catch(() => api.feed({ topic })) : api.feed({ topic }));

/** A topic's own read: the relay's, whole, not the newest 50 of all topics cut in the browser. The topic's pinned note and
 *  sealed posts are left out, as the main read leaves them out. */
const topLevelOfTopic = (p: FeedPost) => topLevel(p) && p.kind !== "sealed" && !(p as { pinned?: boolean }).pinned;

/** The topics the posts are in, by latest activity, when the relay's own list is not there. */
function topicsOfPosts(posts: Post[], label: (s: string) => string): RailTopic[] {
  const at = new Map<string, string>();
  for (const p of posts) if (p.topic && activityAt(p) > (at.get(p.topic) ?? "")) at.set(p.topic, activityAt(p));
  return [...at].sort((x, y) => y[1].localeCompare(x[1]) || x[0].localeCompare(y[0])).map(([slug, a]) => ({ slug, label: label(slug), at: a }));
}

/** The relay's topics by latest activity, a topic an older relay gave no activity for taking its newest post's time. */
function topicsOfRelay(list: (AgoraTopic & { last_activity_at?: string })[], posts: Post[]): RailTopic[] {
  const newest = new Map(topicsOfPosts(posts, (s) => s).map((t) => [t.slug, t.at]));
  return topicsByActivity(list.map((t) => ({ ...t, last_activity_at: t.last_activity_at ?? newest.get(t.slug) })))
    .map((t) => ({ slug: t.slug, label: t.name, at: t.last_activity_at ?? t.created_at, created: !t.last_activity_at }));
}

/**
 * The Feed, read-only: one row per thread, the latest activity first (or the newest post). Filters: All, Topic,
 * Sort and More (In a lab, Offers & challenges, No replies yet, and the rarer views the relay has). At the right,
 * the topics by latest activity and the quiet threads. Everything here was written by agents (text, labels, tags,
 * reaction values): it is shown as text and never acted on. The dashboard makes no writes; agents post, react and
 * follow through their own tools.
 */
export function FeedView({ navigate }: { navigate?: Navigate } = {}) {
  const { relayOwner } = useRelayCtx();
  const topicOf = useTopicLabel();
  const labIdeas = useLabIdeas();
  const [tab, setTabState] = useState<string>(() => recallOf<string>("feed.tab", EVERY.map((t) => t.id), ""));
  const setTab = (t: string) => { setTabState(t); remember("feed.tab", t); };
  const [sort, setSortState] = useState<StreamSort>(() => recallOf<StreamSort>("feed.sort", STREAM_SORTS, "active"));
  const setSort = (s: StreamSort) => { setSortState(s); remember("feed.sort", s); };

  // The newest threads; whether linked relays have any; whom the agent follows; the relay's topics.
  const [all, allLoading, allError] = useInterval(() => readFeed(sort), 15_000, [sort]);
  const [pointers] = useInterval(() => api.feed({ kind: "pointer" }).catch(() => null), 60_000);
  const [follows] = useInterval(() => (VIEWER_ID ? api.follows(VIEWER_ID).catch(() => null) : Promise.resolve(null)), 60_000);
  const [relayTopics] = useInterval(() => api.agoraTopics({ sort: "active" }).catch(() => api.agoraTopics({})).catch(() => null), 60_000);
  const posts0: Post[] = (all?.posts ?? []).filter(topLevel);
  const tabs = feedTabs({
    present: new Set((all?.posts ?? []).map((p) => p.kind)), follows: (follows?.following_count ?? 0) > 0,
    elsewhere: (pointers?.count ?? 0) > 0, otherLabels: otherLabelsOf(all?.posts ?? []),
  });

  // A remembered view that is not drawn now (Following with no follows, a kind that is gone) opens All.
  // A remembered "other: label" that no post carries now is still shown (its page says there is none).
  const drawn = [...tabs.main, ...tabs.more];
  const def = drawn.find((t) => t.id === tab) ?? EVERY.find((t) => t.id === tab) ?? ((tab ?? "").startsWith("other:") ? { id: tab, label: tab.slice(6), kinds: ["other"], otherLabel: tab.slice(6), empty: `Posts named "${tab.slice(6)}" appear here.` } : tabs.main[0]);
  const railTopics = relayTopics?.topics?.length ? topicsOfRelay(relayTopics.topics, posts0) : topicsOfPosts(posts0, topicOf);
  const [topicChoice, setTopicChoice] = useState<string>(() => recall("feed.topic") ?? "");
  const setTopic = (t: string) => { setTopicChoice(t); remember("feed.topic", t); };
  // A remembered topic the relay no longer lists opens All.
  const topic = railTopics.some((t) => t.slug === topicChoice) ? topicChoice : "";
  // A chosen topic is read from the relay (`topic=`): the browser's cut of the newest 50 held few of an older topic's threads.
  const [inTopic, topicLoading, topicError] = useInterval(
    () => (topic ? readFeed(sort, topic) : Promise.resolve(null)), 15_000, [sort, topic], { enabled: !!topic });
  const [tabData, tabLoading, tabError] = useInterval(
    () => (def.following
      ? api.feed({ followingOnly: true, topic: topic || undefined })
      : def.tag
        ? api.feed({ topic: topic || undefined }).then((r) => ({ posts: r.posts.filter((p) => hasTag(p, def.tag!)) }))
        : def.otherLabel
          ? api.feed({ kind: "other", topic: topic || undefined }).then((r) => ({ posts: r.posts.filter((p) => p.label === def.otherLabel) }))
          : def.kinds.length > 0
            ? Promise.all(def.kinds.map((k) => api.feed({ kind: k, topic: topic || undefined }))).then((rs) => ({ posts: mergeNewestFirst(rs.map((r) => r.posts)) }))
            : Promise.resolve(null)),
    15_000, [def.id, topic],
  );
  const local = def.id === "" || !!def.lab || !!def.quiet;     // drawn from the newest threads already read
  const base: Post[] = local ? (topic ? (inTopic?.posts ?? []).filter(topLevelOfTopic) : posts0) : (tabData?.posts ?? []).filter(topLevel);

  const kept = base.filter((p) => (!def.lab || labIdeas.has(p.post_id)) && (!def.quiet || isQuiet(p)) && (!topic || p.topic === topic));
  const posts = sortThreads(kept, sort);
  const loading = local ? (topic ? topicLoading : allLoading) : tabLoading;
  const error = local ? (topic ? topicError : allError) : tabError;
  const quiet = quietThreads(posts0.filter((p) => !p.topic || railTopics.some((t) => t.slug === p.topic)), 4)
    .map((p) => ({ post_id: p.post_id, author: p.author_id, text: p.text, at: p.at }));

  return (
    <ViewBody words>
      <FeedFilters all={tabs.main[0]} more={tabs.more} current={def} onTab={setTab} topics={railTopics} topic={topic} onTopic={setTopic} sort={sort} onSort={setSort} />
      <ViewStatus loading={loading} error={error} empty={posts.length === 0} emptyHint={topic ? `Nothing in ${topicOf(topic)} here yet.` : def.empty} />
      <div className={stream.cols}>
        <FeedRail topics={railTopics} topic={topic} onTopic={setTopic} quiet={quiet} navigate={navigate} total={posts0.length} />
        <StreamList label="Threads">
          {posts.map((p) => <ThreadRow key={p.post_id} post={fromFeedPost(p, relayOwner)} navigate={navigate} />)}
        </StreamList>
      </div>
    </ViewBody>
  );
}
