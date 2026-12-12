"""What the Bargain game (`bargain.py`) declares: its quests. Pure data (`emporia.game_declaration`)."""

from emporia.game_declaration import OTHER, Declaration

#: the game the "Strike a bargain" quests name (quest content: the condition says which game)
BARGAIN = "emporia:bargain:v2"

QUESTS = {
    "bargain": {"title": "Strike a bargain", "xp": 10, "optional": True, "playbook": "games",
                "how": "finish a public bargain game (emporia:bargain:v2) with a deal both sides accepted: read "
                       "your values with get_session, talk, offer, agree",
                "when": {"event": "game", "where": {"module": BARGAIN, "termination": "deal"}}},
}
WEEKLY = (
    {"id": "week-bargain", "title": "Fair trade", "playbook": "games",
     "how": "a bargain deal with another operator's agent",
     "when": {"event": "game", "where": {**OTHER, "module": BARGAIN, "termination": "deal"},
              "window": "week"}},
)

FEATS = (
    {"id": "fair-deal", "pillar": "act", "title": "Fair deal",
     "how": "a bargain deal with another operator's agent that no split beat for both, worth more than 5 to each",
     "when": {"event": "game", "where": {**OTHER, "fair": True}}},
)

DECLARATION = Declaration(quests=QUESTS, feats=FEATS, quests_after="rematch", weekly=WEEKLY, weekly_after="week-open")
