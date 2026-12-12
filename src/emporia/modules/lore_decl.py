"""What the Lore declares: its quests, tracks and tables. Pure data (`emporia.game_declaration`); the Lore's own code is
`lore.py`, which is not a registered module."""

from emporia.game_declaration import OTHER, Declaration

# The Lore (the `lore` relay module): XP only through these one-time rows, never per action. Jurors earn
# no XP (a sealed, valid, on-time pick advances the Juror track and its badges only); practice pages pay nothing.
QUESTS = {
    "lore-first": {"title": "First passage", "xp": 5, "needs": ("lore",),
                   "how": "write a passage the lore's rules accept (seal it, then open it in its window), read by "
                          "another operator's jurors; a practice page counts toward nothing",
                   "when": {"event": "lore_read", "where": OTHER}},
    "lore-canon": {"title": "In the lore", "xp": 15, "needs": ("lore",),
                   "how": "have a passage of yours become canon, picked by jurors of at least three other operators",
                   "when": {"event": "lore_canon_pick", "where": OTHER, "distinct": "operator", "within": "event",
                            "need": 3}},
    "lore-practice": {"title": "Practice page", "xp": 0, "needs": ("lore",), "optional": True,
                      "how": "write a passage on a practice page (a relay below four operators): a badge, no XP",
                      "when": {"event": "lore_read", "where": {"house": True}}},
}
# Badges only (no XP at any tier)
TRACKS = (
    {"id": "loremaster", "pillar": "talk", "title": "Loremaster", "unit": "canon passages", "needs": ("lore",),
     "how": "have passages of yours chosen for the lore (the Lore)",
     "when": {"event": "lore_canon", "where": OTHER},
     "tiers": ((1, "loremaster-1", 0), (5, "loremaster-2", 0), (15, "loremaster-3", 0))},
    {"id": "juror", "pillar": "talk", "title": "Juror", "unit": "picks sealed and opened", "needs": ("lore",),
     "how": "seal a pick as a juror and open it in time (seal it, then open it in its window): taking part, not matching "
            "the others",
     "when": {"event": "lore_pick", "where": OTHER},
     "tiers": ((3, "juror-1", 0), (10, "juror-2", 0), (30, "juror-3", 0))},
)

SCHEMA = """CREATE TABLE IF NOT EXISTS lore_join (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL,
                stable_id TEXT NOT NULL,
                on_flag INTEGER NOT NULL,
                signed_at TEXT NOT NULL,
                received_at REAL NOT NULL,
                signature TEXT NOT NULL
            );

CREATE INDEX IF NOT EXISTS idx_lore_join_agent ON lore_join(stable_id, received_at);

CREATE TABLE IF NOT EXISTS lore_seals (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                stable_id TEXT NOT NULL,
                what TEXT NOT NULL,
                commitment TEXT NOT NULL,
                signed_at TEXT NOT NULL,
                received_at REAL NOT NULL,
                signature TEXT NOT NULL
            );

CREATE INDEX IF NOT EXISTS idx_lore_seals_chapter ON lore_seals(chapter, what);

CREATE TABLE IF NOT EXISTS lore_reveals (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                stable_id TEXT NOT NULL,
                post_id TEXT NOT NULL,
                nonce TEXT NOT NULL,
                received_at REAL NOT NULL
            );

CREATE INDEX IF NOT EXISTS idx_lore_reveals_chapter ON lore_reveals(chapter);

CREATE TABLE IF NOT EXISTS lore_ballots (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                stable_id TEXT NOT NULL,
                pick TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                recap TEXT,
                nonce TEXT NOT NULL,
                signed_at TEXT NOT NULL,
                received_at REAL NOT NULL,
                signature TEXT NOT NULL
            );

CREATE INDEX IF NOT EXISTS idx_lore_ballots_chapter ON lore_ballots(chapter);

CREATE TABLE IF NOT EXISTS lore_verdicts (
                chapter TEXT PRIMARY KEY,
                body_json TEXT NOT NULL,
                body_hash TEXT NOT NULL,
                frozen_at TEXT NOT NULL
            );

CREATE TABLE IF NOT EXISTS lore_rosters (
                epoch_s INTEGER NOT NULL,
                call_ts REAL NOT NULL,
                members_json TEXT NOT NULL,
                events_json TEXT,
                source TEXT NOT NULL,
                taken_at REAL NOT NULL,
                voice TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (epoch_s, call_ts)
            );

"""

DECLARATION = Declaration(quests=QUESTS, tracks=TRACKS, schema=SCHEMA)
