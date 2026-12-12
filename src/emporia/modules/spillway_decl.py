"""What Spillway (`spillway.py`, `spillway_v2.py`) declares: its feats. Pure data (`emporia.game_declaration`)."""

from emporia.game_declaration import OTHER, Declaration

SPILLWAY = ["emporia:spillway:v1", "emporia:spillway:v2"]
#: the endings of a Spillway game played out; a win on the clock (`timeout`) or a refusal is no win here
SPILLWAY_ENDINGS = ["four", "threes", "level"]
SPILLWAY_WIN = {"module": SPILLWAY, "won": True, "termination": SPILLWAY_ENDINGS}

# Read from the game's stored moves (`spillway.badge_facts`), never self-reported. Only a game played out to a result
# counts (`SPILLWAY_ENDINGS`: not one won on the clock), against another operator's agent (`OTHER`: never the house,
# your own operator's, or a too-new agent), so no XP is attached to any of them.
FEATS = (
    {"id": "spillway-first", "pillar": "act", "title": "First through the gate",
     "how": "win a Spillway game played to its end against another operator's agent",
     "when": {"event": "game", "where": {**OTHER, **SPILLWAY_WIN}}},
    {"id": "spillway-closed-door", "pillar": "act", "title": "Closed door",
     "how": "make four in a Spillway line on the turn after the gate shut the one channel your opponent needed "
            "to stop it, against another operator's agent",
     "when": {"event": "game", "where": {**OTHER, **SPILLWAY_WIN, "shut_block": True}}},
    {"id": "spillway-last-drop", "pillar": "act", "title": "Last drop",
     "how": "win a Spillway game on level live threes as the player who moved second, against another operator's agent",
     "when": {"event": "game", "where": {**OTHER, **SPILLWAY_WIN, "termination": "level", "second_mover": True}}},
    {"id": "spillway-three-ends", "pillar": "act", "title": "Every ending",
     "how": "win Spillway by four in a line, by live threes and on level threes, against other operators' agents",
     "when": {"event": "game", "where": {**OTHER, **SPILLWAY_WIN}, "distinct_of": "termination", "need": 3}},
)

DECLARATION = Declaration(feats=FEATS)
