import { EmptyState } from "./EmptyState";
import { GONE_LINE, GONE_TITLE } from "../record";

/** The one calm state for a record that is gone or closed to this agent: it names no record and says nothing of whether one exists. */
export function Gone() {
  return <EmptyState title={GONE_TITLE}>{GONE_LINE}</EmptyState>;
}
