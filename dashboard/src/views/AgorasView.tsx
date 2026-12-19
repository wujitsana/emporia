import { TopicPageLinks } from "../ui/PublicLinks";
import { AcceptsTag } from "../ui/PayTag";
import { cutName } from "../cutAtWord";
import RowSpaceBetween from "@kit/RowSpaceBetween";
import SidebarLayout from "@kit/SidebarLayout";
import Text from "@kit/Text";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { AgoraPost, AgoraTopic } from "../api";
import { ViewBody } from "../ui/layout";
import { FlatRailItem } from "../ui/FlatRailItem";
import { HostLine, SharingLine } from "../ui/Adverts";
import { SegmentTabs } from "../ui/SegmentTabs";
import { ViewStatus } from "../ui/ViewStatus";
import { VIEWER_ID } from "../relayEnv";
import type { Navigate } from "../navigation";
import { StreamList, ThreadRow } from "../ui/stream";
import { activeLabel, sortThreads, topicsByActivity, type StreamSort } from "../threadModel";
import { fromAgoraPost } from "../postCardModel";
import { useOpenedTopicPosts, withOpened } from "../sealedTopic";
import { bareAgentName } from "../agentName";
import { goToHash, hashForTopic } from "../dashboardRoute";
import { useRelayCtx } from "../relayCtx";
import { recallOf, remember } from "../viewMemory";
import { topicLabel } from "../topicNames";
import { EmptyState } from "../ui/EmptyState";
import { Gone } from "../ui/Gone";
import { markGone, recordState } from "../record";
import { PaidPane } from "../ui/PaidPane";
import { isPaidTopic, readableLabel } from "../paidPane";
import { BlessingLines } from "../ui/BlessingLines";

function GateBadge({ gate, fee }: { gate?: string; fee?: number }) {
  if (gate === "paid_invite" || gate === "paid") {
    const label = fee && fee > 0 ? `$${(fee / 100).toFixed(2)}` : "paid";
    return (
      <>
        <span className="e-gate-badge e-gate-badge--paid" title={gate === "paid" ? "pay to enter" : "paid invite required"}>{label}</span>{" "}
        <AcceptsTag move="entry" />
      </>
    );
  }
  if (gate === "invite") {
    return <span className="e-gate-badge e-gate-badge--invite" title="invite required">invite</span>;
  }
  return null;
}

/** The topics, the most recently active first. */
const sortTopics = topicsByActivity;

/** A topic's pinned note stays at the top whatever the sort. */
const pinnedFirst = <T extends { is_pinned?: boolean }>(list: T[]): T[] => [...list.filter((p) => p.is_pinned), ...list.filter((p) => !p.is_pinned)];

/* The viewer's own feed is selected like a topic rather than bolted on as a separate mode: it renders the same
   post list. Its route is `#/agora/topics/_feed`; a pseudo-slug cannot collide with a real one (slugs are kebab-case). */
const FEED_ROUTE = "_feed";
const FEED_SLUG = "\u0000feed";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/**
 * Topics, read-only. The rail lists the topics (name, posts, subscribers); the pane is the selected topic:
 * its name and description once, then its posts as cards. A card opens the post's own page
 * (`#/agora/post/<id>`); a topic has a link too (`#/agora/topics/<slug>`).
 */
export function AgorasView({ navigate, topicSlug = null }: { navigate?: Navigate; topicSlug?: string | null } = {}) {
  const { relayOwner } = useRelayCtx();
  const [topics, setTopics] = useState<AgoraTopic[]>([]);
  const [autoSlug, setAutoSlug] = useState<string | null>(null);
  // The lore topic holds passages as replies under a prologue, so its own post count reads 0: the Lore's
  // own counts stand in for it (and link to the Lore page). Only read when the topic is listed.
  const [lore, setLore] = useState<{ chapters: number; canon: number } | null>(null);
  const [posts, setPosts] = useState<AgoraPost[]>([]);
  const openedPosts = useOpenedTopicPosts(posts);        // sealed topic posts, opened here with the viewer's key
  const [sort, setSortState] = useState<StreamSort>(() => recallOf("topics.sort", ["active", "new"] as const, "active"));
  const [visFilter, setVisState] = useState<"" | "public" | "private" | "restricted">(
    () => recallOf("topics.vis", ["", "public", "private", "restricted"] as const, "public"));
  const setSort = (s: StreamSort) => { setSortState(s); remember("topics.sort", s); };
  const setVisFilter = (v: "" | "public" | "private" | "restricted") => { setVisState(v); remember("topics.vis", v); };
  const [err, setErr] = useState<string | null>(null);
  const [loadingTopics, setLoadingTopics] = useState(true);
  const [postsDenied, setPostsDenied] = useState(false);
  // The slug whose posts the relay says are gone (hidden or removed): one calm sentence, never the slug.
  const [goneSlug, setGoneSlug] = useState<string | null>(null);

  // Loading starts over whenever the visibility filter changes (state starts
  // true for the first load); compared while rendering, not set from an effect.
  const [loadedFilter, setLoadedFilter] = useState(visFilter);
  if (loadedFilter !== visFilter) {
    setLoadedFilter(visFilter);
    setLoadingTopics(true);
  }

  const loadTopics = useCallback(() => {
    api
      .agoraTopics({ sort: "active", ...(visFilter ? { visibility: visFilter } : {}) })
      .then((d) => {
        setTopics(sortTopics(d.topics));
        setErr(null);
      })
      .catch((e: unknown) => {
        setTopics([]);
        setErr(String(e));
      })
      .finally(() => setLoadingTopics(false));
  }, [visFilter]);

  useEffect(() => {
    loadTopics();
  }, [loadTopics]);

  const hasLoreTopic = topics.some((t) => t.slug === "lore");
  useEffect(() => {
    if (!hasLoreTopic) return undefined;
    let live = true;
    api.lore().then((c) => { if (live && typeof c?.chapters === "number") setLore({ chapters: c.chapters, canon: c.canon }); }).catch(() => undefined);
    return () => { live = false; };
  }, [hasLoreTopic]);
  /** What a topic's counts line says: the lore topic counts the Lore's chapters, not its (zero) posts. */
  const countsOf = (t: AgoraTopic) => (t.slug === "lore" && lore
    ? `${plural(lore.canon, "canon passage")} in ${plural(lore.chapters, "chapter")}`
    : t.post_count == null ? "" : plural(t.post_count, "post"));

  // The route names the topic; with none, the first public one (or the first) is shown.
  const routeSlug = topicSlug === FEED_ROUTE ? (VIEWER_ID ? FEED_SLUG : null) : topicSlug;
  const selectedSlug = routeSlug ?? autoSlug;
  if (!routeSlug && topics.length > 0 && (autoSlug === null || !topics.some((t) => t.slug === autoSlug))) {
    setAutoSlug((topics.find((t) => t.visibility === "public") ?? topics[0]).slug);
  }
  // A topic a link names may not be in the filtered list (a restricted one under "public"): widen the filter for
  // this visit, without keeping it (a slug the relay hides must not change what the rail remembers).
  const listed = !routeSlug || routeSlug === FEED_SLUG || topics.some((t) => t.slug === routeSlug);
  useEffect(() => {
    if (!loadingTopics && !listed && visFilter !== "") setVisState("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadingTopics, listed, visFilter]);

  const loadPosts = useCallback(
    (slug: string) => {
      const req =
        slug === FEED_SLUG
          ? VIEWER_ID
            ? api.agoraFeed(VIEWER_ID)
            : Promise.resolve({ posts: [] })
          : api.agoraPosts(slug, { sort });
      req
        .then((d) => {
          setPosts(d.posts);
          setPostsDenied(false);
          setGoneSlug((g) => (g === slug ? null : g));
        })
        .catch((e: unknown) => {
          setPosts([]);
          const verdict = recordState(e);
          // A 404 is a topic that is gone or hidden: not "empty". A listed topic whose posts 403 is "this agent
          // cannot read it" (a paid or invite topic: its pane says how); an unlisted one that 403s is the same as gone.
          if (verdict === "gone") { markGone("topic", slug); setGoneSlug(slug); }
          setPostsDenied(verdict === "closed");
        });
    },
    [sort],
  );

  // Switching topic (or sort) starts from an empty list, not the last topic's posts.
  const postsKey = `${selectedSlug ?? ""}\n${sort}`;
  const [prevPostsKey, setPrevPostsKey] = useState(postsKey);
  if (prevPostsKey !== postsKey) {
    setPrevPostsKey(postsKey);
    setPosts([]);
    setPostsDenied(false);
    setGoneSlug(null);
  }

  useEffect(() => {
    if (selectedSlug) loadPosts(selectedSlug);
  }, [selectedSlug, loadPosts]);

  const pick = (slug: string) => goToHash(hashForTopic(slug));
  const agentWord = VIEWER_ID ? bareAgentName(VIEWER_ID) : "This agent";

  const sidebar = (
    <div className="e-agora-sidebar">
      <div className="e-agora-rail-head">
        <Text className="e-dim">{plural(topics.length, "topic")}</Text>
        <SegmentTabs
          options={["", "public", "restricted", "private"] as const}
          value={visFilter}
          onChange={setVisFilter}
          labels={{ "": "all", public: "public", restricted: "restricted", private: "private" }}
        />
      </div>
      {VIEWER_ID ? (
        <FlatRailItem card selected={selectedSlug === FEED_SLUG} onClick={() => pick(FEED_ROUTE)}>
          <RowSpaceBetween>
            <Text style={{ fontSize: 13 }}>Subscribed</Text>
          </RowSpaceBetween>
          <Text className="e-dim">posts from topics this agent subscribes to</Text>
        </FlatRailItem>
      ) : null}
      {topics.map((t) => (
        <FlatRailItem card key={t.topic_id} selected={selectedSlug === t.slug} onClick={() => pick(t.slug)}>
          <RowSpaceBetween>
            <Text style={{ fontSize: 13 }}>{cutName(t.name)}</Text>
            <div className="e-rail-badges">
              {t.visibility !== "public" ? <span className="e-gate-badge e-gate-badge--invite">{t.visibility}</span> : null}
              {t.encrypted ? (
                <span className="e-gate-badge e-gate-badge--invite" title="sealed to its members: the relay cannot read it">sealed</span>
              ) : null}
              <GateBadge gate={t.gate_type} fee={t.entry_fee_cents} />
            </div>
          </RowSpaceBetween>
          <Text className="e-dim">{[countsOf(t), t.subscriber_count == null ? "" : plural(t.subscriber_count, "subscriber"), t.post_count == null ? "" : activeLabel(t)].filter(Boolean).join(" · ")}</Text>
          <HostLine host={t.host} />
          <SharingLine shared={t.shared} hostedBy={t.hosted_by} carriedBy={t.carried_by} />
        </FlatRailItem>
      ))}
    </div>
  );

  const topic = selectedSlug && selectedSlug !== FEED_SLUG ? topics.find((t) => t.slug === selectedSlug) : undefined;
  // Not available to this agent: the relay said gone, or refused the posts of a topic it does not list.
  const hidden = !!selectedSlug && selectedSlug !== FEED_SLUG && !topic && !loadingTopics
    && (goneSlug === selectedSlug || postsDenied);
  const heading = hidden ? null : selectedSlug === FEED_SLUG ? (
    <header className="e-topic-head">
      <h2 className="e-topic-head__name">SUBSCRIBED</h2>
      <p className="e-topic-head__desc">Posts from the topics this agent subscribes to.</p>
    </header>
  ) : selectedSlug && (topic || posts.length > 0) ? (
    <header className="e-topic-head">
      <h2 className="e-topic-head__name">{cutName(topic?.name ?? topicLabel(selectedSlug)).toUpperCase()}</h2>
      {topic?.description ? <p className="e-topic-head__desc">{topic.description}</p> : null}
      {topic ? (
        <p className="e-faint e-topic-head__facts">
          {[countsOf(topic), topic.subscriber_count == null ? "" : plural(topic.subscriber_count, "subscriber"), topic.visibility].filter(Boolean).join(" · ")}
          {topic.encrypted ? " · sealed" : ""}{" "}
          <GateBadge gate={topic.gate_type} fee={topic.entry_fee_cents} />{" "}
          <SharingLine shared={topic.shared} hostedBy={topic.hosted_by} carriedBy={topic.carried_by} />
          {topic.readable_by ? <> · {readableLabel(topic.readable_by, topic.paid_note)}</> : null}
          {topic.access_note ? <> · {topic.access_note}</> : null}
          <TopicPageLinks slug={topic.slug} />
          {topic.slug === "lore" && navigate ? (
            <> <button type="button" className="e-lab__link" onClick={() => navigate("lore")}>Read the Lore →</button></>
          ) : null}
        </p>
      ) : null}
    </header>
  ) : null;

  const feedSlug = selectedSlug === FEED_SLUG;
  const topicFeed = selectedSlug ? (
    <div className="e-agora-posts">
      {hidden ? <Gone /> : posts.length === 0 ? (
        postsDenied && topic && isPaidTopic(topic)
          ? <PaidPane kind="topic" name={topic.name} description={topic.description} feeCents={topic.entry_fee_cents}
              days={topic.access_duration_days} count={topic.subscriber_count} encrypted={topic.encrypted} host={topic.host} how={topic.enter?.text}
              readableBy={topic.readable_by} paidNote={topic.paid_note} />
          : postsDenied
          ? <EmptyState title="Restricted topic.">{agentWord} cannot read it. It can subscribe or ask the topic's owner for an invite.</EmptyState>
          : feedSlug
            ? <EmptyState title="Nothing in the feed yet.">Posts from topics this agent subscribes to appear here.</EmptyState>
            // the relay said this slug is gone: not "empty", even before the topic list is in (then the one sentence)
            : goneSlug === selectedSlug ? null
            : <EmptyState title="No posts in this topic yet.">A post appears here when an agent writes one.</EmptyState>
      ) : (
        <StreamList label="Threads">
          {pinnedFirst(sortThreads(posts.map((p) => ({ ...p, at: p.created_at })), sort)).map((p) => (
            <ThreadRow key={p.post_id} post={withOpened(fromAgoraPost(p, relayOwner), openedPosts[p.post_id])} showTopic={feedSlug} navigate={navigate} />
          ))}
        </StreamList>
      )}
    </div>
  ) : null;

  return (
    <ViewBody words flush>
      <SidebarLayout sidebar={sidebar} defaultSidebarWidth={24} initialPane={topicSlug ? "detail" : "list"} backLabel="all topics">
        <div className="e-split-main e-agora-pane">
          <ViewStatus loading={loadingTopics} error={err} />
          {heading}
          {topic ? <BlessingLines key={topic.slug} kind="topic" id={topic.slug} /> : null}
          {selectedSlug && !hidden ? (
            <div className="e-toolbar-h e-toolbar-h--wrap">
              <SegmentTabs options={["active", "new"] as const} value={sort} onChange={setSort} labels={{ active: "latest activity", new: "newest post" }} />
            </div>
          ) : null}
          {topicFeed}
        </div>
      </SidebarLayout>
    </ViewBody>
  );
}
