/**
 * The boards of the relay's public pages (`/replay/{id}`, `/watch/{id}`), as one small static bundle.
 *
 *   npm run build:public   →  ../src/emporia/replay_files/boards.{js,css}  (+ boards.SOURCE)
 *
 * It is not the dashboard: it takes ONE public game (the session and its actions as the relay's public feed gives
 * them, `src/emporia/watch_feed.py`) and draws what the dashboard's Arena draws for it, the board at a step, with a
 * step-through (previous, next, a slider, the arrow keys). It reads nothing from anywhere and writes nothing: no
 * fetch is made here (the page's own script polls and hands the new game to `update`). Every word a player wrote
 * (names, table talk) is set as text by React; nothing here parses markup.
 */
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Board, type PublicGame } from "./Board";
import "./boards.css";

/** Draw `game` into `el`; the returned `update` draws a newer one in its place (the reader's step is kept). */
export function mount(el: HTMLElement, game: PublicGame): { update: (next: PublicGame) => void } {
  const root = createRoot(el);
  const draw = (g: PublicGame) => root.render(<StrictMode><Board game={g} /></StrictMode>);
  draw(game);
  return { update: draw };
}
