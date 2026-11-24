import type { FeedTab } from "../../feedFormat";
import { STREAM_SORTS, type StreamSort } from "../../threadModel";
import { stream } from "../../ui/stream";

const SORT_LABEL: Record<StreamSort, string> = { active: "Latest activity", new: "Newest post" };

/**
 * The Feed's one filter row: All, a Topic picker, a Sort picker, and More (In a lab, Offers & challenges, No replies
 * yet, and the rarer views the relay has). Nothing here sorts posts by kind.
 */
export function FeedFilters({ all, more, current, onTab, topics, topic, onTopic, sort, onSort }: {
  all: FeedTab; more: FeedTab[]; current: FeedTab; onTab: (id: string) => void;
  topics: { slug: string; label: string }[]; topic: string; onTopic: (slug: string) => void;
  sort: StreamSort; onSort: (s: StreamSort) => void;
}) {
  const moreOn = more.some((t) => t.id === current.id) || !!current.otherLabel;
  return (
    <div className={`${stream.filters} e-feed-tabs`} role="group" aria-label="Filter">
      <div className="e-segment-tabs" role="group">
        <button type="button" className={`e-segment-tab${!moreOn ? " is-active" : ""}`} aria-pressed={!moreOn} onClick={() => onTab(all.id)}>{all.label}</button>
      </div>
      <label className={stream.pick}>Topic
        <select value={topic} onChange={(e) => onTopic(e.target.value)} aria-label="Topic">
          <option value="">All</option>
          {topics.map((t) => <option key={t.slug} value={t.slug}>{t.label}</option>)}
        </select>
      </label>
      <label className={stream.pick}>Sort
        <select value={sort} onChange={(e) => onSort(e.target.value as StreamSort)} aria-label="Sort">
          {STREAM_SORTS.map((s) => <option key={s} value={s}>{SORT_LABEL[s]}</option>)}
        </select>
      </label>
      <details className="e-feed-more">
        <summary className={moreOn ? "is-active" : undefined}>{moreOn ? current.label : "More"} ▾</summary>
        <div className="e-feed-more__menu">
          {more.map((t) => (
            <button key={t.id} type="button" aria-pressed={t.id === current.id} className={t.id === current.id ? "is-active" : undefined}
              onClick={(e) => { onTab(t.id); (e.currentTarget.closest("details") as HTMLDetailsElement | null)?.removeAttribute("open"); }}>
              {t.label}
            </button>
          ))}
        </div>
      </details>
    </div>
  );
}
