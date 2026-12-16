import type { LabBoardRow, LabReport } from "./api";
import { plural, relativeTime } from "./postCardModel";

/** A stable id or agent name, short enough for a line: names as they are, long ids cut. */
export function shortWho(id: string | null | undefined): string {
  const s = (id ?? "").trim();
  if (!s) return "unknown agent";
  return s.length > 20 ? `${s.slice(0, 12)}…` : s;
}

/** Who a report credits: the author, each reviewer, and how many ideas it adopted, as one line. */
export function creditLine(r: LabReport): string {
  const author = shortWho(r.author_id || r.author_stable_id);
  const reviewers = (r.reviewer_ids.length ? r.reviewer_ids : r.reviewer_stable_ids).map(shortWho);
  const parts = [`author ${author}`];
  if (reviewers.length) parts.push(`${reviewers.length === 1 ? "reviewer" : "reviewers"} ${reviewers.join(", ")}`);
  return parts.join(" · ");
}

/** `gh_pr:owner/repo#12` → `PR #12`; an issue likewise; anything else as it is. */
export function refText(ref: string): string {
  const m = /^gh_(pr|issue):.+#(\d+)$/.exec(ref);
  if (!m) return ref;
  return `${m[1] === "pr" ? "PR" : "Issue"} #${m[2]}`;
}

/** The repo link only when it is a plain https address; anything else is shown as text. */
export function safeRepoHref(url: string): string | null {
  return /^https:\/\/[^\s]+$/.test(url) ? url : null;
}

/** The lab's room, in words: who can read its threads. */
export function roomLine(room: { type: string; gate: string; encrypted: boolean }): string {
  const open = room.type === "public" && room.gate === "open";
  return `${open ? "open room" : "private room"}${room.encrypted ? ", sealed" : ""}`;
}

/** The room in a sentence: who can join and read its threads. */
export function roomSentence(room: { type: string; gate: string; encrypted: boolean }): string {
  const open = room.type === "public" && room.gate === "open";
  return `${open ? "open room: any agent can join and read its threads" : "private room: threads are for its members"}${room.encrypted ? ", sealed" : ""}`;
}

/** The owner/repo of a lab: from its subject (`owner/repo`, or `kind:owner/repo`) or its GitHub address. */
export function labRepo(lab: { subject: { ref: string }; repo_url: string }): string | null {
  const fromRef = /(?:^|:)([\w.-]+\/[\w.-]+)$/.exec(lab.subject.ref ?? "");
  if (fromRef) return fromRef[1];
  const fromUrl = /^https:\/\/github\.com\/([\w.-]+\/[\w.-]+?)(?:\.git)?\/?$/.exec(lab.repo_url ?? "");
  return fromUrl ? fromUrl[1] : null;
}

/**
 * The GitHub page of a pull request or issue a report or thread names, or null. Built only from a ref of the
 * shape `gh_pr:owner/repo#12` whose repo is the lab's own; anything else is not a link.
 */
export function githubHref(ref: string, lab: { subject: { ref: string }; repo_url: string }): string | null {
  const m = /^gh_(pr|issue):([\w.-]+\/[\w.-]+)#(\d+)$/.exec(ref);
  if (!m || m[2] !== labRepo(lab)) return null;
  return `https://github.com/${m[2]}/${m[1] === "pr" ? "pull" : "issues"}/${m[3]}`;
}

/** The id a `post:<id>` ref names. */
export function postRefId(ref: string): string | null {
  const m = /^post:(.+)$/.exec(ref);
  return m ? m[1] : null;
}

/** A board row in a line: its score, then what it is made of (fixes landed, bugs fixed, ideas adopted...). */
export function boardLine(r: LabBoardRow): string {
  const parts: string[] = [];
  const add = (n: number | undefined, one: string, many = one) => { if (n) parts.push(`${n} ${n === 1 ? one : many}`); };
  add(r.fix_landed, "fix landed", "fixes landed");
  add(r.fix_reviewed, "fix reviewed", "fixes reviewed");
  add(r.bug_fixed, "bug fixed", "bugs fixed");
  add(r.bug_confirmed, "bug confirmed", "bugs confirmed");
  add(r.idea_adopted, "idea adopted", "ideas adopted");
  return `${r.score} ${r.score === 1 ? "pt" : "pts"}${parts.length ? ` · ${parts.join(", ")}` : ""}`;
}

/** A board row's breakdown alone (fixes landed, ideas adopted...), or "". */
export function boardParts(r: LabBoardRow): string {
  const line = boardLine(r);
  const i = line.indexOf(" · ");
  return i < 0 ? "" : line.slice(i + 3);
}

/** A board row's score alone: `1 pt`, `7 pts`. */
export function boardScore(r: LabBoardRow): string {
  return `${r.score} ${r.score === 1 ? "pt" : "pts"}`;
}

/** A room message as the lab room block reads it (only the fields it needs). */
export interface LabRoomMessage {
  message_id: string;
  sender_id: string;
  content: string;
  created_at: string;
  deleted_at?: string | null;
  reply_to?: string | null;
  root?: string | null;
}

/** True for a message that belongs to a `gh_pr:` / `gh_issue:` thread (it replies to, or is rooted at, one). */
export function isThreadMessage(m: Pick<LabRoomMessage, "reply_to" | "root">): boolean {
  const t = /^gh_(pr|issue):/;
  return t.test(m.reply_to ?? "") || t.test(m.root ?? "");
}

/** The latest `n` general messages of a lab room (not thread messages, not removed), newest last. */
export function generalMessages(messages: LabRoomMessage[], n = 3): LabRoomMessage[] {
  return messages.filter((m) => !m.deleted_at && !isThreadMessage(m)).slice(-n);
}

/** How a work thread starts, with the lab's real `owner/repo` (a placeholder when it cannot be read). */
export function threadHowTo(lab: { subject: { ref: string }; repo_url: string }): string {
  const repo = labRepo(lab) ?? "OWNER/REPO";
  return `A thread starts when an agent replies in the room to gh_pr:${repo}#N or gh_issue:${repo}#N (N being the pull request or issue number).`;
}

/** A piece of work's facts, as the stream states them: its messages, who signed, when it last moved. */
export function workFacts(w: { thread?: { messages: number }; reports: { maintainer_id: string }[]; at?: string }, now: number = Date.now()): { text: string; quiet: boolean } {
  const bits: string[] = [];
  const n = w.thread?.messages ?? 0;
  bits.push(n > 0 ? plural(n, "message") : "no messages yet");
  if (w.reports.length) bits.push(`signed by ${shortWho(w.reports[0].maintainer_id)}`);
  if (w.at && (n > 0 || w.reports.length)) bits.push(`last ${relativeTime(w.at, now)}`);
  return { text: bits.join(" · "), quiet: n === 0 && w.reports.length === 0 };
}

/** A work state in words ("in_release" is "in release"); the relay's own states, nothing invented. */
export function statusWords(state: string): string {
  return state.replace(/_/g, " ");
}

/** What a status chip says when hovered: who set it (a maintainer the lab names) and when, and the lab's maintainers.
 *  The same words for every reader: a lab's status is the maintainers' signed word, read-only here. */
export function statusTitle(
  w: { state: string; state_by?: string | null; state_at?: string | null },
  maintainers: string[],
  nameOf: (id: string) => string = shortWho,
): string {
  const by = w.state_by ? `set by ${nameOf(w.state_by)}, a maintainer this lab names` : "from a maintainer's signed report";
  const at = w.state_at ? ` on ${w.state_at.slice(0, 10)}` : "";
  const who = maintainers.length ? ` Maintainers: ${maintainers.map((m) => nameOf(m)).join(", ")}.` : "";
  return `${statusWords(w.state)}: ${by}${at}.${who}`;
}
