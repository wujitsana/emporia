import AlertBanner from "@kit/AlertBanner";
import BlockLoader from "@kit/BlockLoader";
import { useFriendlyError } from "../friendlyError";
import { EmptyState } from "./EmptyState";

export function ViewStatus({
  loading,
  error,
  empty,
  emptyHint,
  emptyTitle,
  emptyAsk,
}: {
  loading?: boolean;
  error?: string | null;
  empty?: boolean;
  /** One line on what fills the page. */
  emptyHint?: string;
  emptyTitle?: string;
  /** The sentence to give your agent (shown with a copy button). */
  emptyAsk?: string;
}) {
  const friendly = useFriendlyError();
  if (error) {
    return (
      <AlertBanner>{friendly(error)}</AlertBanner>
    );
  }
  if (loading && empty) {
    return (
      <>
        <BlockLoader />
        <br />
      </>
    );
  }
  if (empty && emptyHint) {
    return <EmptyState title={emptyTitle} ask={emptyAsk}>{emptyHint}</EmptyState>;
  }
  return null;
}
