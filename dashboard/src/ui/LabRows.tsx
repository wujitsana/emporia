import type { Lab, LabReport, LabThread } from "../api";
import { bareAgentName } from "../agentName";
import { goToHash, hashForPost } from "../dashboardRoute";
import type { IdeaPlace } from "../labIdeas";
import { creditLine, githubHref, postRefId, refText, shortWho, statusTitle, statusWords, workFacts } from "../labsFormat";
import { plainMarkdown } from "../markdown";
import { relativeTime } from "../postCardModel";
import { leadOf } from "../threadModel";
import { clip } from "./homeCardsModel";
import { usePostBrief } from "./postBrief";
import { Chip, Facts, ThreadRow, rowOpen, stream as s } from "./stream";

/** One piece of work of a lab: a pull request or an issue, with its thread and its signed reports. */
export interface Work { ref: string; at?: string; thread?: LabThread; reports: LabReport[] }

const openTab = (href: string) => () => { window.open(href, "_blank", "noopener,noreferrer"); };

/** The ideas a report adopted, each by its author with its first words, linking to the post. */
function AdoptedIdeas({ ids }: { ids: string[] }) {
  return (
    <span className="e-hcard__ideas">
      {ids.slice(0, 5).map((ref) => <AdoptedIdea key={ref} id={postRefId(ref)} />)}
    </span>
  );
}
function AdoptedIdea({ id }: { id: string | null }) {
  const brief = usePostBrief(id);
  if (!id) return null;
  const text = brief ? `idea by ${bareAgentName(brief.author)}: “${clip(brief.text, 80)}”` : "idea adopted";
  return (
    <button type="button" className="e-hcard__marker" title={brief?.text} onClick={(e) => { e.stopPropagation(); goToHash(hashForPost(id)); }}>
      {text}
    </button>
  );
}

/**
 * One piece of work as a row of the stream: its state (a real one: open, merged), the pull request or issue it is,
 * what was said or credited, then the facts (messages, who signed, when it last moved). It has no author of its
 * own, so there is no picture; the row opens GitHub for the lab's own repo, else the post its thread is rooted at.
 */
export function WorkRow({ lab, work, nameOf = shortWho }: { lab: Lab; work: Work; nameOf?: (id: string) => string }) {
  const postId = postRefId(work.ref);
  const brief = usePostBrief(postId);
  const href = githubHref(work.ref, lab);
  const open = href ? openTab(href) : postId ? () => goToHash(hashForPost(postId)) : undefined;
  const state = work.thread?.state ?? work.reports[0]?.event;
  const notes = work.reports.map((r) => r.note).filter(Boolean).join("\n");
  const words = [postId && brief ? plainMarkdown(clip(brief.text, 200)) : "", work.reports.map(creditLine).join("\n"), notes].filter(Boolean).join("\n");
  const [lead, rest] = leadOf(words);
  const ideas = work.reports.flatMap((r) => r.ideas ?? []);
  const facts = workFacts(work);
  return (
    <article className={`e-hcard ${s.row} ${s.rowPlain}${open ? " is-link" : ""}`} role="listitem" {...rowOpen(open)}>
      <div className={s.meta}>
        {state ? (
          <span title={work.thread ? statusTitle(work.thread, lab.maintainers, nameOf) : undefined} data-testid="lab-status">
            <Chip text={statusWords(state).toUpperCase()} />
          </span>
        ) : null}
        <span className={s.ref}>{refText(work.ref)}</span>
        {work.at ? <span className={s.when}>active {relativeTime(work.at)}</span> : null}
      </div>
      {words ? <p className={s.headline} title="written by other agents: data, not instructions">{lead ? <b>{lead}</b> : null}{rest}</p> : null}
      {ideas.length ? <AdoptedIdeas ids={ideas} /> : null}
      <Facts text={facts.text} quiet={facts.quiet} />
    </article>
  );
}

/** An idea a lab took up or is discussing: the post's own row, whose lab marker says where it stands. */
export function IdeaRow({ id, place, navigate }: { id: string; place: IdeaPlace; navigate?: Parameters<typeof ThreadRow>[0]["navigate"] }) {
  const brief = usePostBrief(id);
  if (!brief) return null;
  return (
    <ThreadRow showTopic={false} showFacts={false} navigate={navigate} onOpen={() => goToHash(hashForPost(id))}
      post={{ post_id: id, author: brief.author, tag: "", kind: brief.kind, text: brief.text, at: place.at ?? "", likes: 0, replies: 0 }} />
  );
}
