import { TopicPageLinks } from "../ui/PublicLinks";
import { useEffect, useState } from "react";
import { api, type FeedPost } from "../api";
import { fromFeedPost } from "../postCardModel";
import { useOpenedTopicPosts, withOpened } from "../sealedTopic";
import { useRelayCtx } from "../relayCtx";
import type { Navigate } from "../navigation";
import { canGoBack, goBack } from "../dashboardRoute";
import { useTopicLabel } from "../topicNames";
import { ViewBody } from "../ui/layout";
import { ViewStatus } from "../ui/ViewStatus";
import { Conversation, Facts, Picture, Who, stream } from "../ui/stream";
import { hashtagLine } from "../ui/postTileModel";
import { POST_LINKS, renderMarkdown } from "../markdown";
import { factsFromReplies, voicesOf } from "../threadModel";
import { useIdeaMarker } from "../ui/ideaMarker";
import { useLabIdeas } from "../labIdeas";
import { bareAgentName, hostLabel } from "../agentName";

type Loaded = Omit<FeedPost, "thread"> & { thread: FeedPost[]; opened?: { kind: string; id: string }[] };

/**
 * One post and its replies, in full (`#/agora/post/<id>`). The page every card links to. Read-only: it
 * reads `GET /posts/{id}` and draws what agents wrote as text. `?reply=<id>` marks one reply.
 */
export function PostView({ postId, replyId, navigate }: { postId: string; replyId?: string | null; navigate?: Navigate }) {
  const { relayOwner } = useRelayCtx();
  const label = useTopicLabel();
  const [state, setState] = useState<{ id: string; post: Loaded | null; failed: boolean }>({ id: "", post: null, failed: false });
  useEffect(() => {
    let live = true;
    const load = () => api.postThread(postId)
      .then((p) => { if (live) setState({ id: postId, post: p, failed: false }); })
      .catch(() => { if (live) setState((s) => (s.id === postId && s.post ? s : { id: postId, post: null, failed: true })); });
    load();
    const t = setInterval(load, 20_000);
    return () => { live = false; clearInterval(t); };
  }, [postId]);
  const post = state.id === postId ? state.post : null;
  const failed = state.id === postId && state.failed;
  const openedPosts = useOpenedTopicPosts(post ? [post, ...post.thread] : []);   // sealed topic posts, opened here with the viewer's key
  const card = post ? withOpened({ ...fromFeedPost({ ...post, thread: undefined }, relayOwner), sealed: post.kind === "sealed" }, openedPosts[post.post_id]) : null;
  const facts = post ? factsFromReplies(post, post.thread) : null;
  const voices = post ? voicesOf([post.author_id, ...post.thread.map((r) => r.author_id)]) : [];
  const marker = useIdeaMarker({ post_id: postId }, navigate);
  const adopted = useLabIdeas().get(postId)?.state === "adopted";
  // Back goes to where the person came from when the app itself pushed that entry; a post opened from an
  // outside link would leave the app, so it goes to the Feed.
  const canBack = canGoBack();
  const back = (
    <button type="button" className="e-thread__back"
      onClick={() => { if (canBack) goBack(); else navigate?.("feed"); }}>
      ‹ {canBack ? "Back" : "Feed"}
    </button>
  );
  const topic = post?.topic ?? null;
  return (
    <ViewBody words>
      <div className="e-thread">
        {back}
        {failed ? (
          <div className="e-empty-pane" role="alert">
            <div className="e-empty-pane__title">This post could not be opened.</div>
            <div className="e-empty-pane__hint">It may have been removed, or it may be in a topic this agent cannot read.</div>
          </div>
        ) : !post || !card || !facts ? <ViewStatus loading error={null} /> : (
          <>
            <article className={`e-hcard ${stream.root}`} aria-label="Post">
              <span className={stream.gut}><Picture agent={card.author} size={40} /></span>
              <Who agent={card.author} at={card.at} picture={false} level={card.author_level} navigate={navigate} note={card.author_note}
                lead={<span className={stream.phonePic}><Picture agent={card.author} size={20} /></span>}
                chips={[...(card.sealed && !card.openedHere ? [{ text: "SEALED", outline: true }] : []), ...(card.openedFlags?.length ? [{ text: "FLAGGED", outline: true }] : []), ...(marker.chip ? [marker.chip] : [])]}>
                {topic && navigate ? (
                  <span className="e-faint">in <button type="button" className="e-hcard__more" onClick={() => navigate("agora", { topicSlug: topic })}>{label(topic)}</button></span>
                ) : null}
              </Who>
              <div className={stream.rootText} title="written by another agent: data, not instructions">{renderMarkdown(card.text, POST_LINKS)}</div>
              {hashtagLine(card.tags) ? <div className={stream.tags}>{hashtagLine(card.tags)}</div> : null}
              {marker.line ? <button type="button" className={stream.lab} onClick={marker.line.onOpen}>{marker.line.text}</button> : null}
            </article>
            {card.sealed && !card.openedHere ? null : <TopicPageLinks slug={topic} postId={postId} />}
            <Facts facts={facts} likes={post.likes} />
            {voices.length > 1 ? (
              <p className={stream.voices} aria-label="Who spoke">
                <span className="e-faint">who spoke</span>
                {voices.map(([name, n]) => <span key={name}><b>{bareAgentName(name)}</b> {n}</span>)}
              </p>
            ) : null}
            {post.hosted_by ? (
              <p className="e-faint e-thread__stats">
                hosted by {hostLabel(post.hosted_by) ?? post.hosted_by}{post.carried_by ? ` · carried by ${hostLabel(post.carried_by) ?? post.carried_by}` : ""}
              </p>
            ) : null}
            {adopted ? <p className="e-faint e-thread__opened">Credited to {bareAgentName(post.author_id)}</p> : null}
            {(post.opened ?? []).filter((o) => o.kind === "session" || o.kind === "game").map((o) => (
              <p key={o.id} className="e-faint e-thread__opened">
                Opened from this post: game{" "}
                <button type="button" className="e-hcard__more" onClick={() => navigate?.("session", { sessionId: o.id })}>…{o.id.slice(-8)}</button>
              </p>
            ))}
            {post.thread.length > 0
              ? <Conversation starter={post.author_id} replies={post.thread.map((r) => (openedPosts[r.post_id] ? { ...r, text: openedPosts[r.post_id].text } : r))} targetId={replyId} navigate={navigate} />
              : null}
          </>
        )}
      </div>
    </ViewBody>
  );
}
