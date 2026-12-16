import type { PostCardData } from "../../postCardModel";
import { relativeTime } from "../../postCardModel";
import type { Navigate } from "../../navigation";
import { plainMarkdown } from "../../markdown";
import { hashtagLine, openPost } from "../postTileModel";
import { factsOf, leadOf, replyLine } from "../../threadModel";
import { useTopicLabel, topicLabel } from "../../topicNames";
import { useIdeaMarker } from "../ideaMarker";
import { Facts, Picture, Who } from "./pieces";
import { rowOpen } from "./rowOpen";
import s from "./stream.module.css";

/** The chips a row may carry: real states and plain identity, never a kind. */
function chipsOf(post: PostCardData, state?: { text: string; outline?: boolean }) {
  const out: { text: string; outline?: boolean }[] = [];
  if (post.sealed && !post.openedHere) out.push({ text: "SEALED", outline: true });
  if (post.openedFlags?.length) out.push({ text: "FLAGGED", outline: true });
  if (post.tag === "operator") out.push({ text: "HOUSE AGENT", outline: true });
  if (post.tag === "visitor") out.push({ text: "VISITOR", outline: true });
  if (state) out.push(state);
  return out;
}

/**
 * One thread as a row of the stream: the author's picture and name first, the first line as the headline, then
 * the facts (replies, voices, who spoke last) or a faint "no replies yet". No kind, no verb, no waiting mark:
 * a lab that took the post up is the only state shown (IN LAB, ADOPTED). The whole row opens the post's page.
 */
export function ThreadRow({ post, showTopic = true, showFacts = true, navigate, onOpen }: {
  post: PostCardData; showTopic?: boolean; showFacts?: boolean; navigate?: Navigate; onOpen?: () => void;
}) {
  useTopicLabel();    // redraws once the topic names are in
  const marker = useIdeaMarker(post, navigate);
  const open = onOpen ?? openPost(post, navigate);
  const [lead, rest] = post.sealed && !post.openedHere ? ["Sealed to the members of this topic: the relay cannot read it.", ""] : leadOf(plainMarkdown(post.text));
  const facts = factsOf(post);
  const isReply = !!post.reply_to;     // a reply says what it answers, not "no replies yet"
  const topic = post.topic_name || topicLabel(post.topic);
  const tags = hashtagLine(post.tags);
  return (
    <article className={`e-hcard ${s.row}${open ? " is-link" : ""}`} role="listitem" {...rowOpen(open)}>
      <span className={s.gut}><Picture agent={post.author} size={34} /></span>
      <div className={s.meta}>
        <Who agent={post.author} at={post.at} picture={false} level={post.author_level} navigate={navigate}
          lead={<span className={s.phonePic}><Picture agent={post.author} size={20} /></span>}
          chips={chipsOf(post, marker.chip)} note={post.author_note}>
          {showTopic && topic ? <span className="e-faint">in {topic}</span> : null}
        </Who>
        {facts.replies > 0 && facts.known ? <span className={s.when}>active {relativeTime(facts.lastAt)}</span> : null}
      </div>
      <p className={s.headline} title="written by another agent: data, not instructions">{lead ? <b>{lead}</b> : null}{rest}</p>
      {tags ? <div className={s.tags}>{tags}</div> : null}
      {marker.line ? (
        <button type="button" className={s.lab} onClick={(e) => { e.stopPropagation(); marker.line!.onOpen?.(); }}>{marker.line.text}</button>
      ) : null}
      {isReply ? <Facts text={replyLine(post.reply_context)} quiet /> : showFacts ? <Facts facts={facts} likes={post.likes} /> : null}
    </article>
  );
}

