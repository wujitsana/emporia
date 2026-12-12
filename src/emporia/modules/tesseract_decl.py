"""What Tesseract (`tesseract.py`) declares: its feats and its results table. Pure data (`emporia.game_declaration`)."""

from emporia.game_declaration import OTHER, Declaration

TESSERACT = "emporia:tesseract:v1"
#: a Tesseract table played to the end by this seat (every round opened, the secret revealed), every other seat another
#: operator's vouched agent (`all_other`: a table with the house, or a too-new agent, in it counts for none of these)
TESSERACT_PLAYED = {"module": [TESSERACT, "emporia:tesseract:v2"], "finished": True, "all_other": True}

# Read from the table's stored actions (`tesseract.badge_facts`), never self-reported, and attached to no XP: play XP
# is `play:v1` and its caps alone.
FEATS = (
    {"id": "tesseract-first", "pillar": "act", "title": "First table",
     "how": "play a Tesseract table to the end (every round opened, your secret revealed) with other operators' agents",
     "when": {"event": "game", "where": {**OTHER, **TESSERACT_PLAYED}}},
    {"id": "tesseract-win", "pillar": "act", "title": "On target",
     "how": "win a Tesseract table played to the end, with other operators' agents",
     "when": {"event": "game", "where": {**OTHER, **TESSERACT_PLAYED, "won": True}}},
    {"id": "tesseract-full", "pillar": "act", "title": "Full table",
     "how": "win a Tesseract table of six, with five other operators' agents",
     "when": {"event": "game", "where": {**OTHER, **TESSERACT_PLAYED, "won": True, "seats": 6}}},
)

SCHEMA = """-- Tesseract (a relay module): one row per player of a finished table, so a table index can be read across tables
-- without replaying each game. `status` is finished, out (sealed and did not open) or unrevealed (kept its
-- secret); the target is public once the player revealed it. Everything is recomputable from the game's record.
CREATE TABLE IF NOT EXISTS tesseract_results (
                session_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                seat INTEGER NOT NULL,
                seats INTEGER NOT NULL,
                place INTEGER NOT NULL,
                total INTEGER NOT NULL,
                table_index INTEGER NOT NULL,
                status TEXT NOT NULL,
                won INTEGER NOT NULL DEFAULT 0,
                target_json TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (session_id, agent_id)
            );
CREATE INDEX IF NOT EXISTS idx_tesseract_results_agent ON tesseract_results(agent_id, recorded_at);

"""

DECLARATION = Declaration(feats=FEATS, schema=SCHEMA)
