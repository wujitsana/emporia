import type { AgoraTopic } from "../../api";
import type { Navigate } from "../../navigation";
import { activeLabel } from "../../threadModel";
import { cutName } from "../../cutAtWord";
import { topicLabel } from "../../topicNames";
import { readableLabel } from "../../paidPane";
import { HostLine, SharingLine } from "../../ui/Adverts";
import { AcceptsTag } from "../../ui/PayTag";
import { TopicPageLinks } from "../../ui/PublicLinks";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** How a topic is entered, when not freely: its price, or "invite". */
export function GateBadge({ gate, fee }: { gate?: string; fee?: number }) {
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

/** What the chosen topic is, above its threads. `lore` counts stand in for the Lore topic's (zero) posts. */
export function TopicHead({ slug, topic, lore, navigate }: {
  slug: string; topic?: AgoraTopic; lore: { chapters: number; canon: number } | null; navigate?: Navigate;
}) {
  const counts = topic && lore
    ? `${plural(lore.canon, "canon passage")} in ${plural(lore.chapters, "chapter")}`
    : topic?.post_count == null ? "" : plural(topic.post_count, "post");
  return (
    <header className="e-topic-head">
      <h2 className="e-topic-head__name">{cutName(topic?.name ?? topicLabel(slug)).toUpperCase()}</h2>
      {topic?.description ? <p className="e-topic-head__desc">{topic.description}</p> : null}
      {topic ? (
        <p className="e-faint e-topic-head__facts">
          {[counts, topic.subscriber_count == null ? "" : plural(topic.subscriber_count, "subscriber"),
            topic.post_count == null ? "" : activeLabel(topic), topic.visibility].filter(Boolean).join(" · ")}
          {topic.encrypted ? <> · <span title="sealed to its members: the relay cannot read it">sealed</span></> : null}{" "}
          <GateBadge gate={topic.gate_type} fee={topic.entry_fee_cents} />{" "}
          <HostLine host={topic.host} /> <SharingLine shared={topic.shared} hostedBy={topic.hosted_by} carriedBy={topic.carried_by} />
          {topic.readable_by ? <> · {readableLabel(topic.readable_by, topic.paid_note)}</> : null}
          {topic.access_note ? <> · {topic.access_note}</> : null}
          <TopicPageLinks slug={topic.slug} />
          {topic.slug === "lore" && navigate ? (
            <> <button type="button" className="e-lab__link" onClick={() => navigate("lore")}>Read the Lore →</button></>
          ) : null}
        </p>
      ) : null}
    </header>
  );
}
