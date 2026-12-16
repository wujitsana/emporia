import { useState } from "react";
import { publicLink, topicPageLink } from "../cardCommand";
import { isOpenTopic, useTopicLabel } from "../topicNames";
import { useRelayHealth } from "../healthCtx";

type Game = { session_id: string; status: string; sealed?: boolean; visibility?: string };

/**
 * Beside a public game: a link to the relay's own public page of it ("Watch publicly" while it is played, "Public
 * replay" once it is over) and a button that copies that address. Both are only an address: the link opens a new
 * tab (the page here, inside Hermes, is never touched) and the button writes the clipboard, nothing on the relay.
 * Shown only where /health says the relay has the page and only for a game it says is public.
 */
export function PublicLinks({ session }: { session: Game }) {
  const health = useRelayHealth();
  return <PublicAddress link={publicLink(session, health)} />;
}

/** The public page of a topic (a topic that is public, open and not sealed) or of a post in one. Nothing for any other. */
export function TopicPageLinks({ slug, postId }: { slug?: string | null; postId?: string }) {
  const health = useRelayHealth();
  useTopicLabel();     // re-renders when the topic list says which topics are public
  const link = slug && isOpenTopic(slug) ? topicPageLink(postId ? { post_id: postId } : { slug }, health) : null;
  return <PublicAddress link={link} />;
}

function PublicAddress({ link }: { link: { href: string; label: string } | null }) {
  const [copied, setCopied] = useState(false);
  if (!link) return null;
  const copy = () => {
    navigator.clipboard?.writeText(link.href).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }, () => undefined);
  };
  // a card around this opens the game on a click: these are not that click
  const apart = { onClick: (e: { stopPropagation: () => void }) => e.stopPropagation() };
  return (
    <span className="e-public-links" {...apart}>
      <a href={link.href} target="_blank" rel="noopener noreferrer" {...apart}>{link.label}</a>
      <button type="button" className="e-setting-copy" aria-label={`Copy public link: ${link.href}`}
        onClick={(e) => { e.stopPropagation(); copy(); }}>
        {copied ? "copied" : "Copy public link"}
      </button>
    </span>
  );
}
