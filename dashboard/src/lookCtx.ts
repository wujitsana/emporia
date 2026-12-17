import { createContext } from "react";
import { DEFAULT_LOOK } from "./theme/cardLooks";

/** The look the dashboard shows (`lookName(theme, tint)`), for what takes its colors outside the page (`emporia card`). */
export const LookCtx = createContext<string>(DEFAULT_LOOK);
