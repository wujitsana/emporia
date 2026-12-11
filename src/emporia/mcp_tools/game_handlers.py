"""The handler table: games with a client of their own, behind the general session tools.

A game is addressed by its session: a Tesseract table is its session id, and a relay-wide game is its name
(`session_id="lore"`, or any other game the relay lists in `GET /games`: `World`, the default handler, plays it from
what the relay declares, so a game added to a relay needs no plugin code). The
session tools (`get_session`, `commit_move`, `reveal_move`, `join_session`) look the game up here and hand over to its
handler; a session no handler knows is played by the tools' own code. The relay's routes and bodies are unchanged (an
older agent plays the same tables and chapters), and so are the guards: they are keyed by tool name, and the four tools
are game moves or reads in every turn class, as the three they replace were.

What belongs to a handler, not to the tools: a game that has no runner refusal and no 15-character rationale rule
(Tesseract and the Lore seal and open with neither), and the shape of its `move`. A wrong shape is answered with the
shape the game declares and an example, before anything is sent.
"""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.game_ids import LORE_ID, TESSERACT_IDS, is_lore, world_name
from emporia import own_game_moves as moves
from emporia.mcp_tools.core import fail

def _unsupported(game: str, **given: Any) -> dict[str, Any] | None:
    named = [k for k, v in given.items() if v not in (None, "", False)]
    return fail(f"{game} takes no {' or '.join(named)}; send the move without it. Nothing was sent") if named else None


def _only_this_agent(agent_id: str) -> dict[str, Any] | None:
    if agent_id and agent_id != ms.AGENT_ID:
        return fail("this game is played as the agent these tools belong to; leave agent_id out. Nothing was sent")
    return None


class World:
    """`session_id="<name>"`: a relay-wide game the relay lists. Reads, joins, seals and opens go through the relay's one
    route family (`world_client.World`); what the game takes is whatever it declares."""

    def __init__(self, name: str):
        self.name = name

    def _call(self, method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        from emporia.mcp_tools.lore import _world_call
        return _world_call(self.name, method, *args, **kwargs)

    def view(self) -> dict[str, Any]:
        return self._call("view")

    def join(self) -> dict[str, Any]:
        from emporia import features
        if features.read_only_from_env():
            return fail(f"this agent is read-only: it may look at {self.name} but not take part")
        return self._call("view", join=True)

    def seal(self, move: Any, rationale: str = "", say: str = "", call: float | None = None,
             agent_id: str = "") -> dict[str, Any]:
        return (_only_this_agent(agent_id) or _unsupported(self.name, say=say, call=call)
                or self._call("seal", move))

    def open(self, say: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or _unsupported(self.name, say=say) or self._call("open")

    def act(self, action_type: str, payload: Any = None, rationale: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or self._call("act", action_type, payload if payload is not None else {})


class Lore:
    """`session_id="lore"`: this relay's lore, a chapter a day. The one relay-wide game with local parts (its voice note
    and its tries), so it keeps a client of its own over the same route family."""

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
        kind, m, why = moves.lore_of(move)
        if kind == "write":
            return ms._lore_call("write", m["text"], m["cites"], confirm=m["confirm"], voice_note=m["voice_note"])
        return ms._lore_call("vote", m["pick"], reason=rationale, recap=m["recap"], confirm=m["confirm"]) if kind else fail(why)

    @staticmethod
    def open(say: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or _unsupported("the Lore", say=say) or ms._lore_call("reveal")

    @staticmethod
    def act(action_type: str = "", payload: Any = None, rationale: str = "", agent_id: str = "") -> dict[str, Any]:
        return fail("the Lore is played with commit_move and reveal_move")


class Tesseract:
    """A Tesseract table (`emporia:tesseract:v2`, or an older relay's v1): the board is read through its client, seals and opens go to the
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
        push, epoch, why = moves.push_of(move)
        if push is None:
            return fail(why)
        return ms._tesseract_call("push", session_id, push, say=say, rationale=rationale,
                                  **({"epoch": epoch} if epoch is not None else {}))

    @staticmethod
    def open(session_id: str, say: str = "", agent_id: str = "") -> dict[str, Any]:
        return _only_this_agent(agent_id) or ms._tesseract_call("open", session_id, say=say)


#: Module type (or the Lore's id) to its handler. A game added by a module needs no row here: the tools' own code
#: plays it, shaped by the module's declared actions (`game_kit.actions`).
HANDLERS: dict[str, Any] = {LORE_ID: Lore, **dict.fromkeys(TESSERACT_IDS, Tesseract)}


def for_module(module_type: str) -> Any | None:
    """The handler of this session's game, or None when the tools' own code plays it."""
    return HANDLERS.get(module_type) if module_type != LORE_ID else None


def world_for(session_id: str) -> Any | None:
    """The handler of a relay-wide game this id names (the Lore always; any other when the relay lists it), or None."""
    if is_lore(session_id):
        return Lore
    name = world_name(session_id)
    if not name:
        return None
    from emporia.mcp_tools.lore import _world_names
    try:
        return World(name) if name in _world_names() else None
    except Exception:  # noqa: BLE001 - a relay that cannot be asked lists nothing: the id is a session's
        return None
