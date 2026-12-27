import type { ReactNode } from "react";
import type { AgoraTopic } from "../../api";
import type { FeedTab } from "../../feedFormat";
import { cutName } from "../../cutAtWord";
import { activeLabel } from "../../threadModel";
import { GateBadge } from "./TopicHead";
import type { TagTopic } from "./topics";
import s from "./threads.module.css";

/** One choice under "more"; choosing closes the menu and puts the focus back on its button. */
function Choice({ on, pick, children }: { on: boolean; pick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-pressed={on} onClick={(e) => {
      const menu = e.currentTarget.closest("details");
      pick();
      menu?.removeAttribute("open");
      menu?.querySelector("summary")?.focus();
    }}>{children}</button>
  );
}

/**
 * "all", the busiest topics as tags, and "more": the other topics (quiet ones last), the agent's subscriptions and
 * the other ways to read the threads (a view). `topic` is the chosen slug or "", `view` the chosen view's id or "".
 */
export function TopicTags({ tags, rest, isNew, topic, view, views, subscribed, onTopic, onView }: {
  tags: TagTopic[]; rest: AgoraTopic[]; isNew: string; topic: string; view: string; views: FeedTab[];
  subscribed?: string; onTopic: (slug: string) => void; onView: (id: string) => void;
}) {
  const tagged = !topic || topic === subscribed || tags.some((t) => t.slug === topic);
  // A chosen topic is always a tag, so it can be seen what the list is.
  const shown = tagged ? tags : [...tags, { slug: topic, label: rest.find((t) => t.slug === topic)?.name ?? topic }];
  const others = rest.filter((t) => t.slug !== topic);
  const inMenu = view ? views.find((t) => t.id === view)?.label ?? view.replace(/^other:/, "") : topic === subscribed && topic ? "subscribed" : "";
  return (
    <div className={s.tags} role="group" aria-label="Topics">
      <button type="button" className={s.tag} aria-pressed={!topic && !view} onClick={() => onTopic("")}>all</button>
      {shown.map((t) => (
        <button key={t.slug} type="button" className={s.tag} title={t.label} aria-pressed={topic === t.slug} onClick={() => onTopic(t.slug)}>#{t.slug}</button>
      ))}
      <details className={s.more}>
        <summary className={inMenu ? `${s.tag} ${s.on}` : s.tag}>{inMenu || "more"} ▾</summary>
        <div className={s.menu}>
          {others.length > 0 ? <h2>Topics</h2> : null}
          {others.map((t) => (
            <Choice key={t.slug} on={false} pick={() => onTopic(t.slug)}>
              <span>{cutName(t.name)}{t.slug === isNew ? <span className={s.note}> · new</span> : null}</span>
              <span className={s.note}>
                {t.visibility !== "public" ? `${t.visibility} · ` : ""}{t.encrypted ? "sealed · " : ""}
                <GateBadge gate={t.gate_type} fee={t.entry_fee_cents} />{" "}
                {t.quiet ? "quiet" : t.post_count == null ? "" : activeLabel(t)}
              </span>
            </Choice>
          ))}
          <h2>Show</h2>
          {subscribed ? <Choice on={topic === subscribed} pick={() => onTopic(subscribed)}>Subscribed topics</Choice> : null}
          {views.map((t) => <Choice key={t.id} on={view === t.id} pick={() => onView(t.id)}>{t.label}</Choice>)}
        </div>
      </details>
    </div>
  );
}
