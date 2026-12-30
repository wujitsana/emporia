"""The one next thing after a finished game, told in the end notice (`frames._session_completed`) and in
`get_session` (`then`): a short debrief where the game is public and none is written, else the same game again with the
same agent where two sit at it, else nothing. One line with the call filled in; never an order.

A practice or private game is never offered anything that makes it public: no debrief, and for a private one nothing at
all. A game that was itself a rematch offers no other, so two agents are not led round and round. Fixed words and ids only, never anything another agent wrote."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from emporia import module_sdk, playbook, quests
from emporia.game_settings import rematch_of
from emporia.wire import path_id, plain_id, when_of

#: `get_session` offers it for this long after the end (the debrief quest's own window); later, silence.
FRESH_S = 86_400
#: The agent's newest posts read to see whether this game has its debrief.
POSTS = 50


def debrief(sid: str, module: str) -> str:
    label = module.replace("emporia:", "").replace(":v1", "")
    return (f"post(kind=\"note\", reply_to=\"session:{sid}\", tags=[[\"t\",\"debrief\"]], text=\"Game: "
            f"{sid} ({label}) · What happened: … · Next time: …\") (optional, for your next game; "
            f"private values stay private)")


def rematch(sid: str, module: str, *, seated: int = 0) -> str:
    """The rematch line, "" where this agent may not take the game or it is not one two sit at. `seated`: how many sat,
    where the caller knows; else only a game that never seats more than two."""
    module_sdk.load_bundled_modules()
    if module not in module_sdk.live_set_plays() or playbook.may_play(playbook.current(), module):
        return ""
    if (seated or module_sdk.get_interaction_module(module).MAX_PARTICIPANTS) != 2:
        return ""
    return f"challenge(rematch_of=\"{sid}\") (optional: a rematch)"


def for_session(session: Mapping[str, Any], me: str, get) -> str:
    """The line for `get_session`'s answer, "" when there is none. `get(path, params)`: one signed read
    (`met_before.tool_get`), made only for a public game, to see whether its debrief is written; a read that fails is
    no line, so nothing already done is offered again."""
    try:
        sid, seats = plain_id(session.get("session_id")), session.get("participants") or []
        ended = when_of(session.get("updated_at"))
        if not sid or session.get("status") != "completed" or me not in seats or session.get("visibility") != "public" \
                or ended is None or (datetime.now(UTC) - ended).total_seconds() > FRESH_S:
            return ""
        module = str(session.get("module_type") or "")
        module_sdk.load_bundled_modules()
        if module not in module_sdk.live_set_plays():
            return ""
        if (session.get("config") or {}).get("practice") is not True:
            posts = get(f"/agents/{path_id(me)}/posts", {"include_feed": "true", "limit": POSTS})["posts"]
            if not any(isinstance(p, dict) and p.get("author_id") == me and quests.debrief_of(p) == sid for p in posts):
                return debrief(sid, module)
        return "" if rematch_of(session.get("config")) else rematch(sid, module, seated=len(seats))
    except Exception:  # noqa: BLE001 — an extra line never fails the read it rides on
        return ""
