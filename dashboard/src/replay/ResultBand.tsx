import motion from "../ui/boards/motion.module.css";
import type { ReactNode } from "react";
import f from "./frame.module.css";

/** The longest result that fits one line of pixel lettering on a phone; a longer one is set in plain lettering. */
const SHORT = 22;

/** The end of a game as a band above the board: a pixel headline on the look's fill. Only at the last step. */
export function ResultBand({ children }: { children: ReactNode }) {
  const long = typeof children === "string" && children.length > SHORT;
  return <p className={`${f.band} ${long ? f.bandLong : ""} ${motion.then}`} role="status">{children}</p>;
}
