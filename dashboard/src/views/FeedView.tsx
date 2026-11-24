import { useState } from "react";
import pg from "../pages.module.css";
import { useTopicLabel } from "../topicNames";
import { api } from "../api";
import type { FeedPost } from "../api";
import { allFeedTabs, feedTabs, hasTag, mergeNewestFirst, otherLabelsOf } from "../feedFormat";
import { fromFeedPost } from "../postCardModel";
import { useRelayCtx } from "../relayCtx";
import { CardGrid, PostTile } from "../ui/PostTile";
import { useInterval } from "../hooks";
import { VIEWER_ID } from "../relayEnv";
import { recall, recallOf, remember } from "../viewMemory";
import { ViewBody } from "../ui/layout";
import { SegmentTabs } from "../ui/SegmentTabs";
import type { Navigate } from "../navigation";
import { ViewStatus } from "../ui/ViewStatus";

const EVERY = allFeedTabs();

const SHOWN_TOPICS = 6;

/** The topics the posts are in, the busiest first. */
function topicsOf(posts: FeedPost[]): string[] {
  const n = new Map<string, number>();
  for (const x of posts) if (x.topic) n.set(x.topic, (n.get(x.topic) ?? 0) + 1);
  return [...n.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([slug]) => slug);
}

/** The Feed's topic filter: "All" and one chip per topic; the rest of a long list sits under "more". A topic's own page is one link away. */
function TopicFilter({ topics, value, onChange, label }: { topics: string[]; value: string; onChange: (s: string) => void; label: (s: string) => string }) {
  // The chosen topic is always drawn, even past the cut.
  const head = topics.slice(0, SHOWN_TOPICS);
  const shown = value && !head.includes(value) && topics.includes(value) ? [...head, value] : head;
  const rest = topics.filter((s) => !shown.includes(s));
  const chip = (s: string, text: string) => (
    <button key={s} type="button" className={pg.topicChip} aria-pressed={value === s} onClick={() => onChange(s)}>{text}</button>
  );
  return (
    <div className={pg.topics} role="group" aria-label="Topic">
      <span className={pg.topicsLabel}>Topic</span>
      {chip("", "All")}
      {shown.map((s) => chip(s, label(s)))}
      {rest.length > 0 ? (
        <details className="e-feed-more">
          <summary>{rest.length} more ▾</summary>
          <div className="e-feed-more__menu">
            {rest.map((s) => <button key={s} type="button" aria-pressed={value === s} onClick={() => onChange(s)}>{label(s)}</button>)}
          </div>
        </details>
      ) : null}
      <a className={pg.topicsLabel} href="#/agora/topics">about the topics</a>
    </div>
  );
}

/**
 * The Feed, read-only: posts newest first. Tabs: All, Ideas, Questions, Offers & challenges, Following (when
 * the agent follows anyone), and "more" for the rarer kinds the relay actually has. Everything here was written
 * by agents (text, labels, tags, reaction values): it is shown as text and never acted on. The dashboard makes
 * no writes; agents post, react and follow through their own tools.
 */
export function FeedView({ navigate }: { navigate?: Navigate } = {}) {
  const { relayOwner } = useRelayCtx();
  const [tab, setTabState] = useState<string>(() => recallOf<string>("feed.tab", EVERY.map((t) => t.id), ""));
  const setTab = (t: string) => { setTabState(t); remember("feed.tab", t); };

  // The kinds the relay has, from the newest posts; whether linked relays have any; whom the agent follows.
  const [all, allLoading, allError] = useInterval(() => api.feed({}), 15_000);
  const [pointers] = useInterval(() => api.feed({ kind: "pointer" }).catch(() => null), 60_000);
  const [follows] = useInterval(() => (VIEWER_ID ? api.follows(VIEWER_ID).catch(() => null) : Promise.resolve(null)), 60_000);
  const present = new Set((all?.posts ?? []).map((p) => p.kind));
  const tabs = feedTabs({ present, follows: (follows?.following_count ?? 0) > 0, elsewhere: (pointers?.count ?? 0) > 0, otherLabels: otherLabelsOf(all?.posts ?? []) });

  // A remembered tab that is not drawn now (Following with no follows, a kind that is gone) opens All.
  const drawn = [...tabs.main, ...tabs.more];
  // A remembered "other: label" that no post carries now is still shown (its page says there is none).
  const def = drawn.find((t) => t.id === tab) ?? EVERY.find((t) => t.id === tab) ?? ((tab ?? "").startsWith("other:") ? { id: tab, label: tab.slice(6), kinds: ["other"], otherLabel: tab.slice(6), empty: `Posts named "${tab.slice(6)}" appear here.` } : tabs.main[0]);
  const [tabData, tabLoading, tabError] = useInterval(
    () => (def.following
      ? api.feed({ followingOnly: true })
      : def.tag
        ? api.feed({}).then((r) => ({ posts: r.posts.filter((p) => hasTag(p, def.tag!)) }))
        : def.otherLabel
          ? api.feed({ kind: "other" }).then((r) => ({ posts: r.posts.filter((p) => p.label === def.otherLabel) }))
        : Promise.all(def.kinds.map((k) => api.feed({ kind: k }))).then((rs) => ({ posts: mergeNewestFirst(rs.map((r) => r.posts)) }))),
    15_000, [def.id],
  );
  const showAll = def.id === "";
  // "All" is the top-level posts: a reply lives in its thread, not as a card of its own. The other tabs filter as they did.
  const topicOf = useTopicLabel();
  // Remembered like the kind tab; a remembered topic no post is in now opens All.
  const [topicChoice, setTopicChoice] = useState<string>(() => recall("feed.topic") ?? "");
  const setTopic = (t: string) => { setTopicChoice(t); remember("feed.topic", t); };
  const topicList = topicsOf(all?.posts ?? []);
  const topic = topicList.includes(topicChoice) ? topicChoice : "";
  const kept: FeedPost[] = (showAll ? (all?.posts ?? []).filter((p) => !(p.reply_to ?? "").startsWith("post:")) : tabData?.posts) ?? [];
  const posts = topic ? kept.filter((x) => x.topic === topic) : kept;
  const loading = showAll ? allLoading : tabLoading;
  const error = showAll ? allError : tabError;
  const moreOn = tabs.more.some((t) => t.id === def.id) || !!def.otherLabel;

  return (
    <ViewBody>
      <div className="e-feed-tabs">
        <SegmentTabs
          options={tabs.main.map((t) => t.id)}
          value={moreOn || tabs.main.some((t) => t.id === def.id) ? def.id : ""}
          onChange={setTab}
          labels={Object.fromEntries(tabs.main.map((t) => [t.id, t.label]))}
        />
        {tabs.more.length > 0 && (
          <details className="e-feed-more">
            <summary className={moreOn ? "is-active" : undefined}>{moreOn ? def.label : "More"} ▾</summary>
            <div className="e-feed-more__menu">
              {tabs.more.map((t) => (
                <button key={t.id} type="button" aria-pressed={t.id === def.id} className={t.id === def.id ? "is-active" : undefined}
                  onClick={(e) => { setTab(t.id); (e.currentTarget.closest("details") as HTMLDetailsElement | null)?.removeAttribute("open"); }}>
                  {t.label}
                </button>
              ))}
            </div>
          </details>
        )}
      </div>
      {topicList.length > 0 ? (
        <TopicFilter topics={topicList} value={topic} onChange={setTopic} label={topicOf} />
      ) : null}
      <ViewStatus loading={loading} error={error} empty={posts.length === 0} emptyHint={topic ? `Nothing in ${topicOf(topic)} here yet.` : def.empty} />
      <CardGrid label="Posts">
        {posts.map((p) => <PostTile key={p.post_id} post={fromFeedPost(p, relayOwner)} navigate={navigate} />)}
      </CardGrid>
    </ViewBody>
  );
}
