import motion from "../ui/boards/motion.module.css";
import type { ReactNode } from "react";
import f from "./frame.module.css";

/** The end of a game as a band above the board: a pixel headline on the look's fill. Only at the last step. */
export function ResultBand({ children }: { children: ReactNode }) {
  return <p className={`${f.band} ${motion.then}`} role="status">{children}</p>;
}
