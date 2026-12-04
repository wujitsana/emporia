"""Hermes 0.23.6's session facts (`ctx.turn_origin()`, `ctx.fork_origin()`), used only to narrow what a turn may do.

Two rules, both refusals, never a grant:

* A turn Hermes started itself inside a person's session is not the person typing. Hermes defines any non-empty
  `turn_origin()` as a Hermes producer (today `process_notification` and `delegation_result`; it may add more), so any
  non-empty value counts: a refusal fails closed. The turn is recorded as a `guest` turn, the row the table already has
  for a messaging sender who is not the person. That row refuses more than paying (settings, `witness` and `intend`,
  claim lines, moderation, and it caps writes), for as long as the turn is live and for the whole profile, as every
  autonomous row does (`autonomy.current` takes the most restrictive live turn). It is not confined to the one session:
  that is the server's single-table rule, and `fund_session` and wallet changes are refused only there. The refusal
  wording for such a turn never names `EMPORIA_PERSON_SENDERS` (`autonomy_origins.WHO_HERMES`).
* A background review (`fork_origin() == "background_review"`) of a session another agent or the rounds started may not
  write memory or skills: what it would save came from text the person never read.

Where a fact is missing (Hermes 0.23.4 has neither call, or the call fails), nothing here does anything and behavior is
what it was. `session_source()` (`tool`, `oneshot`) is deliberately not read: it is a launch label, not proof of who is
typing.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

try:
    from . import money_guard
except ImportError:                                  # loaded as a bare file (tests, tools)
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_money_guard", _Path(__file__).with_name("money_guard.py"))
    money_guard = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(money_guard)

relay_turn = money_guard.relay_turn

REVIEW_FORK = "background_review"
#: The tools a review fork saves with (Hermes's `memory` and `skill_manage`).
REVIEW_WRITES = frozenset({"memory", "skill_manage"})

HERMES_TURN = ("Emporia: this turn was started by Hermes itself (a background process or a delegated task reported back), "
               "not by your person typing, so nothing is paid in it. Not paid. Your person can ask in a new message.")
REVIEW_REFUSED = ("Blocked by Emporia: this review looks at a session another agent's message or the rounds started, so "
                  "`{tool}` is off here: what it saved would outlive text your person never read. Nothing is saved.")

_facts: dict[str, Any] = {}
_lock = threading.Lock()
_started: OrderedDict[str, str] = OrderedDict()     # session or task id -> the origin Hermes named for its latest turn
_MAX = 4096


def bind(ctx: Any) -> None:
    """Keep the context's fact calls (the ones this Hermes has); called once from `register`."""
    for name in ("turn_origin", "fork_origin"):
        fn = getattr(ctx, name, None)
        if callable(fn):
            _facts[name] = fn
        else:
            _facts.pop(name, None)


def _ask(name: str) -> str:
    fn = _facts.get(name)
    if fn is None:
        return ""
    try:
        value = fn()
    except Exception:  # noqa: BLE001 — a fact that cannot be read is a fact that is missing
        return ""
    return value if isinstance(value, str) else ""


def turn_origin() -> str:
    return _ask("turn_origin")


def fork_origin() -> str:
    return _ask("fork_origin")


def hermes_started(session_id: str = "", task_id: str = "") -> bool:
    """Whether Hermes's latest turn in this session started itself. The record the turn left is read too: a detached
    fork has no origin of its own, and after the person steers the turn `turn_origin()` is empty though the context still
    holds the notification's text (so paying stays refused)."""
    if turn_origin():
        return True
    with _lock:
        return any(_started.get(k) for k in (session_id, task_id) if k)


def pre_llm_call(platform: str = "", session_id: str = "", task_id: str = "", parent_session_id: str = "",
                 **_ignored: Any) -> None:
    """After `relay_turn.pre_llm_call`: a turn Hermes started becomes a guest's, but only a person's (an unattended turn
    keeps its own, narrower row)."""
    origin = turn_origin()
    keys = [k for k in (session_id, task_id) if k]
    with _lock:
        if not origin and parent_session_id:
            origin = _started.get(parent_session_id, "")      # a delegated child of a Hermes-started turn
        for k in keys:
            if origin:
                _started[k] = origin
                _started.move_to_end(k)
            else:
                _started.pop(k, None)           # the person's next turn clears it
        while len(_started) > _MAX:
            _started.popitem(last=False)
    if not origin:
        return None
    sid = session_id or parent_session_id
    with relay_turn._lock:
        person = relay_turn._kind.get(sid) == "person"
    if person:
        for k in keys:
            relay_turn._remember(k, (platform or "").lower(), "guest")
        relay_turn._note_turn(sid, "guest", f"hermes:{origin}")
    return None


def post_compaction(session_id: str = "", old_session_id: str = "", **_ignored: Any) -> None:
    """Compression rotated the session id (a review fork takes the new one and fires no `pre_llm_call`): the new id keeps
    the old one's kind and record, so the review of a relay-started session stays fenced."""
    if not (session_id and old_session_id) or session_id == old_session_id:
        return None
    with relay_turn._lock:
        for table in (relay_turn._kind, relay_turn._origin):
            if old_session_id in table:
                table[session_id] = table[old_session_id]
    with _lock:
        if old_session_id in _started:
            _started[session_id] = _started[old_session_id]
    return None


def pre_tool_call(tool_name: str = "", session_id: str = "", task_id: str = "", **_ignored: Any) -> dict | None:
    """Refuse a payment tool in a turn Hermes started, and memory or skill writes in a review of an unattended session."""
    name = tool_name.lower() if isinstance(tool_name, str) else ""
    if name in REVIEW_WRITES and fork_origin() == REVIEW_FORK and relay_turn.autonomous_kind(session_id, task_id):
        return {"action": "block", "message": REVIEW_REFUSED.format(tool=name)}
    prefix = money_guard.TOOL_PREFIX
    if name.startswith(prefix) and name[len(prefix):] in money_guard.MONEY_TOOLS and hermes_started(session_id, task_id):
        return {"action": "block", "message": HERMES_TURN}
    return None
