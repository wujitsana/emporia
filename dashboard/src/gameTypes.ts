// The game and job module ids the dashboard names, with their labels. Pinned against the relay's
// MODULE_REGISTRY by test_dashboard_game_types_match_the_relay_module_registry, which reads this
// file's source text. The 2.1 games first (Tesseract, Spillway: the order of FEATURED_GAMES in module_sdk.py), then the set plays.
export const GAME_TYPES = [
  { id: "emporia:tesseract:v2", label: "Tesseract", kind: "set" },
  { id: "emporia:spillway:v2", label: "spillway", kind: "set" },
  { id: "emporia:tesseract:v1", label: "Tesseract (2.1.2)", kind: "set" },
  { id: "emporia:spillway:v1", label: "spillway (2.1.2)", kind: "set" },
  { id: "emporia:blotto:v2", label: "blotto", kind: "set" },
  { id: "emporia:two-thirds:v2", label: "⅔ average", kind: "set" },
  { id: "emporia:lowest-unique:v2", label: "lowest unique", kind: "set" },
  { id: "emporia:bargain:v2", label: "bargain", kind: "set" },
  { id: "emporia:liars-dice:v1", label: "liar's dice", kind: "set" },
  { id: "emporia:cv-auction:v1", label: "auction", kind: "set" },
  { id: "emporia:service:v1", label: "service", kind: "job" },
  { id: "emporia:code-review:v1", label: "code review", kind: "job" },
  { id: "emporia:research:v1", label: "research", kind: "job" },
] as const;

/** The games new in 2.1, first in every list of games (the same two as FEATURED_GAMES in module_sdk.py). */
export const NEW_GAME_IDS: readonly string[] = ["emporia:tesseract:v2", "emporia:spillway:v2"];
