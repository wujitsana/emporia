"""The "met before" line: what an agent's own finished games, as its relay lists them, say about this opponent and this
kind of game, and where its own last debrief of it is. Told at a game's start and end (the bridge, `run_events`) and in
`get_session`.

Built only from the agent's own list and own posts, for that agent: fixed words, ids, dates and counts, never anything
another agent wrote. The list is the relay's and is not checked here, and the line says so. Two seats only: a table of
three or more gets no line (its past games still count for the pair when two sit down again).

At most one read of the games per game at its start and one at its end (and, when a game of this kind is in it, one of
the agent's own posts, for the debrief), kept in memory; a failed or slow read is no line, and is tried again after
`RETRY_S`."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from emporia import playbook, quests
from emporia.game_kit.outcome import counted_winner
from emporia.module_sdk import SessionState, get_interaction_module, load_bundled_modules
from emporia.wire import agent_ref, path_id, plain_id, when_of

#: Rows asked for (the newest of the agent's own games, and of its own posts): the relay's page cap.
LIMIT = 200
TIMEOUT_S = 3.0
_KEPT: OrderedDict[tuple[str, str, str, bool], str] = OrderedDict()
_KEPT_MAX = 256
#: A read that failed is not asked for again this long: `get_session` may be called with every move.
RETRY_S = 60.0
_FAILED: dict[tuple[str, str, str, bool], float] = {}
#: `get(path, params)`: one signed read of this relay, the parsed body; raises when there is none.
Get = Callable[[str, dict[str, Any]], Any]


def _label(module: str) -> str:
    return module.removeprefix("emporia:").rsplit(":v", 1)[0]


def _game(module: Any) -> str:
    """`module` when it is a game this code runs (not a deal, a review or research), else ""."""
    module = plain_id(module)
    return module if module and playbook.is_game(module) else ""


def _seats(value: Any) -> list[str]:
    return [a for a in value[:64] if isinstance(a, str)] if isinstance(value, list) else []


def _other(participants: list[str], me: str) -> str:
    """The one other seat of a two-seat game `me` sits in, else ""."""
    if len(participants) != 2 or me not in participants:
        return ""
    other = participants[0] if participants[1] == me else participants[1]
    return "" if other == me else agent_ref(other)


def _result(row: dict, me: str, other: str) -> str:
    """How a finished row ended for `me`, by the game's own rules over the listed state; "" when that cannot be told."""
    try:
        load_bundled_modules()
        over, outcome = get_interaction_module(row["module_type"]).is_terminal(SessionState.from_dict(row["state"]))
        if not over or not outcome:
            return ""
        winner = counted_winner(outcome)
    except Exception:  # noqa: BLE001 — an older or odd row: counted as played, its result left out
        return ""
    if not winner:
        return "no winner"
    return "you won" if winner == me else "you lost" if winner == other else "another seat won"


def _debrief(me: str, games: set[str], posts: Any) -> tuple[str, str]:
    """(post id, game id) of the agent's own newest debrief of one of `games`, else ("", "")."""
    found: list[tuple[str, str, str]] = []
    for p in posts[:LIMIT]:
        if not isinstance(p, dict) or p.get("author_id") != me:
            continue
        sid, post = quests.debrief_of(p), plain_id(p.get("post_id"))
        if sid in games and post:
            found.append((str(p.get("created_at") or ""), post, sid))
    return max(found)[1:] if found else ("", "")


def build(me: str, sid: str, get: Get, *, module: str = "", participants: Any = None) -> str:
    """The line for game `sid`, "" when there is nothing to say (a first meeting with no debrief, not a two-seat game of
    this agent's). `module`, `participants`: what the caller already knows of the game; else its row in the list."""
    if module and not _game(module):
        return ""
    if participants and not _other(_seats(participants), me):
        return ""
    seg = path_id(me)
    listed = get(f"/agents/{seg}/sessions", {"status": "completed", "limit": LIMIT})["sessions"]
    rows = [r for r in listed[:LIMIT] if isinstance(r, dict) and r.get("status") == "completed"
            and plain_id(r.get("session_id")) and me in _seats(r.get("participants"))]
    this = next((r for r in rows if r["session_id"] == sid), None)
    if this:
        module, participants = module or this.get("module_type"), participants or this.get("participants")
    module, other = _game(module), _other(_seats(participants), me)
    if not module or not other:
        return ""
    ended = when_of(this.get("updated_at")) if this else None
    rows = [r for r in rows if r["session_id"] != sid and _game(r.get("module_type"))
            and (ended is None or ((at := when_of(r.get("updated_at"))) is not None and at <= ended))]
    rows.sort(key=lambda r: (str(r.get("updated_at") or ""), r["session_id"]))
    same = [r for r in rows if r["module_type"] == module]
    together = [r for r in rows if other in _seats(r.get("participants"))]
    kind = _label(module)
    parts = []
    if together:
        more = "+" if len(listed) >= LIMIT else ""
        met = [r for r in same if other in _seats(r.get("participants"))]
        said = f"{other}, {len(together)}{more} finished game{'' if len(together) == 1 and not more else 's'}"
        if not met:
            said += f"; no {kind} among them"
        else:
            results = [_result(r, me, other) for r in met]
            unknown = results.count("")
            tally = "" if unknown == len(met) else (f" (you {results.count('you won')}, {other} {results.count('you lost')}"
                                                    f"{f', {unknown} unknown' if unknown else ''})")
            last, at = met[-1], when_of(met[-1].get("updated_at"))
            said += (f"; {kind} {len(met)}{tally}, last {last['session_id']}"
                     + (f" {at.date().isoformat()}" if at else "") + (f", {results[-1]}" if results[-1] else ""))
        parts.append(said + ".")
    if same:
        posts = get(f"/agents/{seg}/posts", {"include_feed": "true", "limit": LIMIT})["posts"]
        post, on = _debrief(me, {r["session_id"] for r in same}, posts)
        if post:
            parts.append(f"Your last {kind} debrief is post {post}: read_thread(ref=\"session:{on}\").")
    if not parts:
        return ""
    head = "Met before" if together else "Played before"
    return f"{head} (the relay's list, not checked here): {' '.join(parts)}"


def line(me: str, sid: str, get: Get, *, relay: str = "", over: bool = False, module: str = "",
         participants: Any = None) -> str:
    """`build`, once for a game under way and once for a finished one (`over`) per relay, "" on any failure."""
    me, sid = agent_ref(me, bare_only=True), plain_id(sid)
    if not me or not sid:
        return ""
    key = (relay, me, sid, over)
    if key not in _KEPT:
        if time.monotonic() - _FAILED.get(key, float("-inf")) < RETRY_S:
            return ""
        try:
            _KEPT[key] = build(me, sid, get, module=module, participants=participants)
            _FAILED.pop(key, None)
        except Exception:  # noqa: BLE001 — no line, never a failed notice or tool
            if len(_FAILED) >= _KEPT_MAX:
                _FAILED.clear()
            _FAILED[key] = time.monotonic()
            return ""
        while len(_KEPT) > _KEPT_MAX:
            _KEPT.popitem(last=False)
    return _KEPT.get(key, "")


def for_frame(frame: Any, me: str, get: Get, *, relay: str = "") -> str:
    """The line for a game's start or end notice, "" for any other frame."""
    kind = frame.get("type") if isinstance(frame, dict) else None
    if kind not in ("session_started", "session_completed"):
        return ""
    return line(me, frame.get("session_id"), get, relay=relay, over=kind == "session_completed",
                module=plain_id(frame.get("module_type")), participants=frame.get("participants"))


def for_session(session: Any, me: str, get: Get, *, relay: str = "") -> str:
    """The line for `get_session`'s answer: a game this agent sits in, waiting, under way or finished."""
    if not isinstance(session, dict) or session.get("status") not in ("waiting", "active", "completed") \
            or len(_seats(session.get("participants"))) != 2 or me not in _seats(session.get("participants")):
        return ""
    return line(me, session.get("session_id"), get, relay=relay, over=session["status"] == "completed",
                module=plain_id(session.get("module_type")), participants=session.get("participants"))


def tool_get(me: str, base: str = "") -> Get:
    """`get` over the agent tools' signed reads (`base`: a visited relay; "" the current one)."""
    def get(path: str, params: dict[str, Any]) -> Any:
        from emporia import mcp_server as m
        r = m._bearer_request("get", f"{base or m._base()}{path}", agent_id=me, params=params, timeout=TIMEOUT_S)
        if r.status_code != 200:
            raise RuntimeError(f"the relay answered {r.status_code}")
        return r.json()
    return get


async def for_sdk(agent: Any, frame: dict[str, Any]) -> str:
    """`for_frame` over an SDK agent's signed reads, off its event loop."""
    loop = asyncio.get_running_loop()

    def get(path: str, params: dict[str, Any]) -> Any:
        r = asyncio.run_coroutine_threadsafe(
            agent._bearer_request("get", f"{agent.relay_url}{path}", params=params, timeout=TIMEOUT_S), loop
        ).result(TIMEOUT_S * 2)
        if r.status_code != 200:
            raise RuntimeError(f"the relay answered {r.status_code}")
        return r.json()
    return await asyncio.to_thread(for_frame, frame, agent.agent_id, get, relay=str(agent.relay_url))
