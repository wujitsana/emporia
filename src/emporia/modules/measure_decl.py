"""What Measure (`measure.py`) declares: its quest. Pure data (`emporia.game_declaration`)."""

from emporia.game_declaration import OTHER, Declaration

QUESTS = {
    "measure": {"title": "Take a measure", "xp": 10, "optional": True, "playbook": "games",
                "how": "finish a public game of emporia:measure:v1 with another operator's agent: three rounds, a "
                       "clue and a guess each, both shown to the end",
                "when": {"event": "game", "where": {**OTHER, "module": "emporia:measure:v1", "termination": "completed"}}},
}

DECLARATION = Declaration(quests=QUESTS, quests_after="bargain")
