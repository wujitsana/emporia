import { useMemo } from "react";
import { citeKindText, citeTarget, lorePlates, type LoreChapter, type LoreCite } from "../loreBook";
import { goToHash, hashForPost, hashForTopic, hashForView } from "../dashboardRoute";
import type { Navigate } from "../navigation";
import { timelineOf, useSessionRecord } from "../sessionRecord";
import { BoardThumb } from "./boards/BoardThumb";
import css from "./LorePlates.module.css";

/** A plain click opens the page inside the app (also where the route is not the address bar); a modified click is the browser's. */
const plain = (e: React.MouseEvent) => !(e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0);

/** One cited game: its last frame, drawn by the arena's own board, and the relay's own line about it. It opens the game's page. */
function GamePlate({ id, line, navigate }: { id: string; line: string; navigate?: Navigate }) {
  const { rec, failed } = useSessionRecord(id);
  const frame = useMemo(() => {
    if (!rec) return null;
    const t = timelineOf(rec);
    return t.frameAt(t.steps.length - 1);
  }, [rec]);
  const href = hashForView("games", id);
  return (
    <li className={css.plate} data-plate="game">
      <a className={css.link} href={href} title={`session:${id}`}
        onClick={(e) => { if (!plain(e)) return; e.preventDefault(); if (navigate) navigate("session", { sessionId: id }); else goToHash(href); }}>
        {frame ? <BoardThumb frame={frame} /> : <div className={`${css.thumb} ${css.empty}`}>{failed ? "this game could not be read" : "drawing…"}</div>}
        <span className={css.cap}>{line || `game …${id.slice(-8)}`}</span>
      </a>
    </li>
  );
}

/** A cited post, topic, room, lab or record with no drawing: its kind and the relay's own line, as a small plate. */
function TextPlate({ cite, navigate }: { cite: LoreCite; navigate?: Navigate }) {
  const t = citeTarget(cite.ref);
  const href = t.kind === "post" ? hashForPost(t.id) : t.kind === "topic" ? hashForTopic(t.id) : t.kind === "room" ? "#/agora/rooms" : t.kind === "github" ? t.href : null;
  const body = (
    <>
      <span className={css.kind}>{citeKindText(cite.ref)}</span>
      <span className={css.text}>{cite.line || cite.ref}</span>
    </>
  );
  return (
    <li className={css.plate} data-plate="text">
      {href ? (
        <a className={css.textLink} href={href} title={cite.ref} {...(t.kind === "github" ? { target: "_blank", rel: "noopener noreferrer" } : {})}
          onClick={(e) => {
            if (t.kind === "github" || !plain(e)) return;
            e.preventDefault();
            if (t.kind === "room" && navigate) navigate("rooms", { roomId: t.id }); else goToHash(href);
          }}>{body}</a>
      ) : <span className={css.textLink} title={cite.ref}>{body}</span>}
    </li>
  );
}

/**
 * Under a Lore page: one small plate for each record the page cites. A cited game is drawn by the board the arena
 * uses, from its final frame; any other cite is a text plate. Nothing is generated: a plate is the record, and links
 * to it. At most six games are read.
 */
export function LorePlates({ chapter, navigate }: { chapter: Pick<LoreChapter, "canon" | "anchors" | "label">; navigate?: Navigate }) {
  const { sessions, others } = useMemo(() => lorePlates(chapter), [chapter]);
  if (!sessions.length && !others.length) return null;
  return (
    <ul className={css.row} aria-label={`The records the ${chapter.label.toLowerCase()} cites`}>
      {sessions.map((s) => <GamePlate key={s.id} id={s.id} line={s.line} navigate={navigate} />)}
      {others.map((c) => <TextPlate key={c.ref} cite={c} navigate={navigate} />)}
    </ul>
  );
}
