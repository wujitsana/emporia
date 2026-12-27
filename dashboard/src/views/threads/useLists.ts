import { api } from "../../api";
import type { FeedPost } from "../../api";
import { feedTabs, hasTag, mergeNewestFirst, otherLabelsOf, allFeedTabs, type FeedTab } from "../../feedFormat";
import { fromAgoraPost, fromFeedPost, type PostCardData } from "../../postCardModel";
import { useRelayCtx } from "../../relayCtx";
import { VIEWER_ID } from "../../relayEnv";
import { useTopicLabel } from "../../topicNames";
import { useLabIdeas } from "../../labIdeas";
import { useOpenedTopicPosts, withOpened } from "../../sealedTopic";
import { markGone, recordState } from "../../record";
import { isQuiet, sortThreads, type StreamSort, type Summarized } from "../../threadModel";
import { useKept } from "./threadsMemory";
import { useTopics } from "./topics";

/** The posts of the topics the agent subscribes to, chosen like a topic (`#/agora/topics/_feed`: no real slug is it). */
export const SUBSCRIBED = "_feed";
const EVERY = allFeedTabs();
const NONE: never[] = [];

type Post = FeedPost & Summarized;
const topLevel = (p: FeedPost) => !(p.reply_to ?? "").startsWith("post:");

/** The feed read in the order asked for; a relay that does not know `sort=active` (2.1.0 and older) gets the plain read. */
const readFeed = (sort: StreamSort) =>
  (sort === "active" ? api.feed({ sort: "active" }).catch(() => api.feed({})) : api.feed({}));

/** What a view that is not a cut of the newest posts reads. */
function readView(view: FeedTab): Promise<{ posts: FeedPost[] }> {
  if (view.following) return api.feed({ followingOnly: true });
  if (view.tag) return api.feed({}).then((r) => ({ posts: r.posts.filter((p) => hasTag(p, view.tag!)) }));
  if (view.otherLabel) return api.feed({ kind: "other" }).then((r) => ({ posts: r.posts.filter((p) => p.label === view.otherLabel) }));
  return Promise.all(view.kinds.map((kind) => api.feed({ kind }))).then((rs) => ({ posts: mergeNewestFirst(rs.map((r) => r.posts)) }));
}

/** A topic's pinned note stays at the top whatever the sort. */
const pinnedFirst = <T extends { is_pinned?: boolean }>(list: T[]): T[] => [...list.filter((p) => p.is_pinned), ...list.filter((p) => !p.is_pinned)];

/** The view chosen under "more", if it can be shown: a remembered one that is not drawn now opens all, while a
 *  remembered "other: label" is still shown (it says there is none). */
function viewOf(tab: string, views: FeedTab[]): FeedTab | undefined {
  if (!tab) return undefined;
  if (tab.startsWith("other:")) {
    const label = tab.slice(6);
    return views.find((t) => t.id === tab) ?? { id: tab, label, kinds: ["other"], otherLabel: label, empty: `Posts named "${label}" appear here.` };
  }
  return views.find((t) => t.id === tab) ?? EVERY.find((t) => t.id === tab);
}

/**
 * What the page reads and the rows it shows without a search: the newest threads (or a view of them), one topic's
 * posts, or the subscribed topics'. `slug` is the route's topic or "", `tab` the view chosen under "more".
 */
export function useLists(slug: string, tab: string, sort: StreamSort) {
  const { relayOwner } = useRelayCtx();
  const topicOf = useTopicLabel();
  const labIdeas = useLabIdeas();
  const subscribed = slug === SUBSCRIBED;
  const topicName = subscribed ? "" : slug;

  // The newest threads; whether linked relays have any; whom the agent follows.
  const all = useKept(`feed\n${sort}`, () => readFeed(sort), 15_000);
  const pointers = useKept("pointers", () => api.feed({ kind: "pointer" }).catch(() => null), 60_000);
  const follows = useKept("follows", () => api.follows(VIEWER_ID!).catch(() => null), 60_000, !!VIEWER_ID);
  const allPosts: Post[] = all.value?.posts ?? NONE;
  const views = feedTabs({
    present: new Set(allPosts.map((p) => p.kind)), follows: (follows.value?.following_count ?? 0) > 0,
    elsewhere: (pointers.value?.count ?? 0) > 0, otherLabels: otherLabelsOf(allPosts),
  }).more;
  const view = slug ? undefined : viewOf(tab, views);

  const topics = useTopics(allPosts.filter(topLevel), topicOf);
  const topic = topicName ? topics.listed.find((t) => t.slug === topicName) : undefined;

  // Each of the other lists is read only while it is the one shown.
  const fromView = !!view && !view.lab && !view.quiet;
  const viewRead = useKept(`view\n${view?.id}`, () => readView(view!), 15_000, fromView);
  const topicRead = useKept(`topic\n${topicName}\n${sort}`, () => api.agoraPosts(topicName, { sort }).catch((e: unknown) => {
    if (recordState(e) === "gone") markGone("topic", topicName);
    throw e;
  }), 15_000, !!topicName);
  const subscribedRead = useKept("subscribed", () => api.agoraFeed(VIEWER_ID!), 15_000, subscribed);
  const lore = useKept("lore", () => api.lore(), 60_000, topicName === "lore").value;
  const agora = subscribed ? subscribedRead.value?.posts : topicName ? topicRead.value?.posts : undefined;
  const opened = useOpenedTopicPosts(agora ?? NONE);     // sealed topic posts, opened here with the viewer's key

  const read = subscribed ? subscribedRead : topicName ? topicRead : fromView ? viewRead : all;
  const cut: Post[] = (fromView ? viewRead.value?.posts ?? NONE : allPosts).filter(topLevel);
  const rows: { post: PostCardData; reply?: FeedPost }[] = agora
    ? pinnedFirst(sortThreads(agora.map((p) => ({ ...p, at: p.created_at })), sort))
      .map((p) => ({ post: withOpened(fromAgoraPost(p, relayOwner), opened[p.post_id]) }))
    : slug ? []
      : sortThreads(cut.filter((p) => (!view?.lab || labIdeas.has(p.post_id)) && (!view?.quiet || isQuiet(p))), sort)
        .map((p) => ({ post: fromFeedPost(p, relayOwner) }));

  return { views, view, topics, topic, read, topicRead, lore, rows };
}
