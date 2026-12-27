import { TopicPageLinks } from "../ui/PublicLinks";
import { api, type FeedPost } from "../api";
import { useRecord } from "../record";
import { Gone } from "../ui/Gone";
import { fromFeedPost, kindMarks } from "../postCardModel";
import { useOpenedTopicPosts, withOpened } from "../sealedTopic";
import { useRelayCtx } from "../relayCtx";
import type { Navigate } from "../navigation";
import { canGoBack, goBack, goToHash } from "../dashboardRoute";
import { threadsMemory } from "./threads/threadsMemory";
import { useTopicLabel } from "../topicNames";
import { ViewBody } from "../ui/layout";
import { ViewStatus } from "../ui/ViewStatus";
import { Conversation, Facts, Line, Words, stream } from "../ui/stream";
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
  // Read every 20 s. A post that turns hidden or removed (or closed to this agent) stops the asking and leaves the screen.
  const rec = useRecord<Loaded>("post", postId, () => api.postThread(postId), { pollMs: 20_000 });
  const post = rec.data;
  const gone = rec.state === "gone" || rec.state === "closed";
  const failed = rec.state === "retry" && !post;
  const openedPosts = useOpenedTopicPosts(post ? [post, ...post.thread] : []);   // sealed topic posts, opened here with the viewer's key
  const card = post ? withOpened({ ...fromFeedPost({ ...post, thread: undefined }, relayOwner), sealed: post.kind === "sealed" }, openedPosts[post.post_id]) : null;
  const facts = post ? factsFromReplies(post, post.thread) : null;
  const voices = post ? voicesOf([post.author_id, ...post.thread.map((r) => r.author_id)]) : [];
  const marker = useIdeaMarker({ post_id: postId }, navigate);
  const adopted = useLabIdeas().get(postId)?.state === "adopted";
  // "‹ Threads" returns to the list as it was: the browser's Back when the post was opened from it, else its address.
  const back = (
    <button type="button" className="e-thread__back"
      onClick={() => { if (threadsMemory.opened === postId && canGoBack()) goBack(); else goToHash(threadsMemory.listHash); }}>
      ‹ Threads
    </button>
  );
  const topic = post?.topic ?? null;
  return (
    <ViewBody words>
      <div className="e-thread">
        {back}
        {gone ? <Gone /> : failed ? (
          <div className="e-empty-pane" role="alert">
            <div className="e-empty-pane__title">This post could not be opened.</div>
            <div className="e-empty-pane__hint">Can't reach the relay. Try again in a moment.</div>
          </div>
        ) : !post || !card || !facts ? <ViewStatus loading error={null} /> : (
          <>
            <article className={`e-hcard ${stream.root}`} aria-label="Post">
              <Line agent={card.author} at={card.at} level={card.author_level} navigate={navigate} note={card.author_note}
                chips={[...(card.sealed && !card.openedHere ? [{ text: "SEALED", outline: true }] : []), ...(card.openedFlags?.length ? [{ text: "FLAGGED", outline: true }] : []), ...(marker.chip ? [marker.chip] : []), ...kindMarks(card.kind, card.label)]}>
                {topic && navigate ? (
                  <span className="e-faint">in <button type="button" className="e-hcard__more" onClick={() => navigate("feed", { topicSlug: topic })}>{label(topic)}</button></span>
                ) : null}
              </Line>
              <Words block className={stream.rootText} text={card.text} draw={(shown) => renderMarkdown(shown, POST_LINKS)} />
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
