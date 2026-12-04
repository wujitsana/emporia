"""The move shapes of the games with a client of their own (a Tesseract table, the Lore), checked one way for the agent
tools (`mcp_tools.game_handlers`) and the SDK (`sdk_own_games`): each returns what to send, or why nothing is."""

from __future__ import annotations

from typing import Any

PUSH_SHAPE = ('a Tesseract push is {channel: whole number}, e.g. {"WX>W": 4, "YZ>Z": -3} (at most 4 channels, 4 '
              'units on one, 8 in all); an empty {} is legal')
SCRIBE_SHAPE = ('the Lore, scribe: move = {"text": "...", "cites": ["post:...", ...]}, optionally "confirm": true '
                'and "voice_note": "..."')
JUROR_SHAPE = ('the Lore, juror: move = a candidate\'s post id or "none" (or {"pick": id, "recap": "up"|"down"}), '
               'rationale = your reason (at most 140 characters)')


def push_of(move: Any) -> tuple[dict | None, str]:
    """(the push, "") for a Tesseract move, bare or as {"push": ...}; (None, why) for anything else."""
    push = move.get("push") if isinstance(move, dict) and set(move) == {"push"} else move
    return (push, "") if isinstance(push, dict) else (None, f"{PUSH_SHAPE}. Nothing was sealed")


def lore_of(move: Any) -> tuple[str, dict[str, Any], str]:
    """("write", its fields, "") for a scribe's text, ("vote", its fields, "") for a juror's pick, or ("", {}, why)."""
    if isinstance(move, dict) and "text" in move:
        extra = set(move) - {"text", "cites", "confirm", "voice_note"}
        if extra or not isinstance(move.get("text"), str) or not isinstance(move.get("cites"), list):
            return "", {}, f"{SCRIBE_SHAPE}. Nothing was sealed"
        return "write", {"text": move["text"], "cites": move["cites"], "confirm": move.get("confirm") is True,
                         "voice_note": move.get("voice_note")}, ""
    pick, recap = (move.get("pick"), move.get("recap")) if isinstance(move, dict) else (move, None)
    if isinstance(pick, str) and pick.strip() and (not isinstance(move, dict) or set(move) <= {"pick", "recap"}):
        return "vote", {"pick": pick, "recap": recap}, ""
    return "", {}, f"{SCRIBE_SHAPE}; {JUROR_SHAPE}. Nothing was sealed"
