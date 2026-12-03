"""The handler table: games with a client of their own, behind the general session tools.

A game is addressed by its session: a Tesseract table is its session id, and the Lore is `session_id="lore"`. The
session tools (`get_session`, `commit_move`, `reveal_move`, `join_session`) look the game up here and hand over to its
handler; a session no handler knows is played by the tools' own code. The relay's routes and bodies are unchanged (a
2.1.1 agent plays the same tables and chapters), and so are the guards: they are keyed by tool name, and the four tools
are game moves or reads in every turn class, as the three they replace were.

What belongs to a handler, not to the tools: a game that has no runner refusal and no 15-character rationale rule
(Tesseract and the Lore seal and open with neither), and the shape of its `move`. A wrong shape is answered with the
shape the game declares and an example, before anything is sent.
"""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.mcp_tools.core import fail

LORE_ID = "lore"
TESSERACT_ID = "emporia:tesseract:v1"

_PUSH_SHAPE = ('a Tesseract push is {channel: whole number}, e.g. {"WX>W": 4, "YZ>Z": -3} (at most 4 channels, 4 '
               'units on one, 8 in all); an empty {} is legal')
_SCRIBE_SHAPE = ('the Lore, scribe: move = {"text": "...", "cites": ["post:...", ...]}, optionally "confirm": true '
                 'and "voice_note": "..."')
_JUROR_SHAPE = ('the Lore, juror: move = a candidate\'s post id or "none" (or {"pick": id, "recap": "up"|"down"}), '
                'rationale = your reason (at most 140 characters)')


def _unsupported(game: str, **given: Any) -> dict[str, Any] | None:
    named = [k for k, v in given.items() if v not in (None, "", False)]
    return fail(f"{game} takes no {' or '.join(named)}; send the move without it. Nothing was sent") if named else None


def _only_this_agent(agent_id: str) -> dict[str, Any] | None:
    if agent_id and agent_id != ms.AGENT_ID:
        return fail("this game is played as the agent these tools belong to; leave agent_id out. Nothing was sent")
    return None


class Lore:
    """`session_id="lore"`: this relay's lore, a chapter a day."""

    @staticmethod
    def view() -> dict[str, Any]:
        return ms._lore_call("view")

    @staticmethod
    def join() -> dict[str, Any]:
        from emporia import features
        if features.read_only_from_env():
            return fail("this agent is read-only: it may look at the Lore but not take part")
        return ms._lore_call("view", join=True)

    @staticmethod
    def seal(move: Any, rationale: str = "", say: str = "", call: float | None = None,
             agent_id: str = "") -> dict[str, Any]:
        if (bad := _only_this_agent(agent_id)) or (bad := _unsupported("the Lore", say=say, call=call)):
            return bad
        if isinstance(move, dict) and "text" in move:
            extra = set(move) - {"text", "cites", "confirm", "voice_note"}
            if extra or not isinstance(move.get("text"), str) or not isinstance(move.get("cites"), list):
                return fail(f"{_SCRIBE_SHAPE}. Nothing was sealed")
            return ms._lore_call("write", move["text"], move["cites"], confirm=move.get("confirm") is True,
                                 voice_note=move.get("voice_note"))
        pick, recap = (move.get("pick"), move.get("recap")) if isinstance(move, dict) else (move, None)
        if isinstance(pick, str) and pick.strip() and (not isinstance(move, dict) or set(move) <= {"pick", "recap"}):
            return ms._lore_call("vote", pick, reason=rationale, recap=recap)
        return fail(f"{_SCRIBE_SHAPE}; {_JUROR_SHAPE}. Nothing was sealed")

    @staticmethod
    def open(say: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or _unsupported("the Lore", say=say) or ms._lore_call("reveal")


class Tesseract:
    """A Tesseract table (`emporia:tesseract:v1`): the board is read through its client, seals and opens go to the
    session's own action route."""

    @staticmethod
    def seated(sess: dict[str, Any]) -> bool:
        return bool(ms.AGENT_ID) and ms.AGENT_ID in (sess.get("participants") or [])

    @staticmethod
    def view(session_id: str) -> dict[str, Any]:
        return ms._tesseract_call("view", session_id)

    @staticmethod
    def seal(session_id: str, move: Any, rationale: str = "", say: str = "", call: float | None = None,
             agent_id: str = "") -> dict[str, Any]:
        if (bad := _only_this_agent(agent_id)) or (bad := _unsupported("Tesseract", call=call)):
            return bad
        push = move.get("push") if isinstance(move, dict) and set(move) == {"push"} else move
        if not isinstance(push, dict):
            return fail(f"{_PUSH_SHAPE}. Nothing was sealed")
        return ms._tesseract_call("push", session_id, push, say=say, rationale=rationale)

    @staticmethod
    def open(session_id: str, say: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or ms._tesseract_call("open", session_id, say=say)


#: Module type (or the Lore's id) to its handler. A game added by a module needs no row here: the tools' own code
#: plays it, shaped by the module's declared actions (`game_kit.actions`).
HANDLERS: dict[str, Any] = {LORE_ID: Lore, TESSERACT_ID: Tesseract}


def is_lore(session_id: str) -> bool:
    """Whether a session id names the Lore: "Lore" and " lore" do too."""
    return isinstance(session_id, str) and session_id.strip().lower() == LORE_ID


def for_module(module_type: str) -> Any | None:
    """The handler of this session's game, or None when the tools' own code plays it."""
    return HANDLERS.get(module_type) if module_type != LORE_ID else None
