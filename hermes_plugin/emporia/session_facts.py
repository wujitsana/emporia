"""Hermes's session facts (`ctx.turn_origin()`, `ctx.fork_origin()` from 0.23.6; `ctx.turn_client()`,
`ctx.session_viewers()`, `ctx.session_source()`, `ctx.in_delegated_child()` and `ctx.current_cron_execution()` where a
later Hermes has them), used only to narrow what a turn may do.

Three rules, all refusals, never a grant:

* A turn Hermes started itself inside a person's session is not the person typing. Hermes defines any non-empty
  `turn_origin()` as a Hermes producer (today `process_notification` and `delegation_result`; it may add more), so any
  non-empty value counts: a refusal fails closed. The turn is recorded as a `guest` turn, the row the table already has
  for a messaging sender who is not the person. That row refuses more than paying (settings, `witness` and `intend`,
  claim lines, moderation, and it caps writes), for as long as the turn is live and for the whole profile, as every
  autonomous row does (`autonomy.current` takes the most restrictive live turn). It is not confined to the one session:
  that is the server's single-table rule, and wallet changes are refused only there. The refusal
  wording for such a turn never names `EMPORIA_PERSON_SENDERS` (`autonomy_origins.WHO_HERMES`).
* A background review (`fork_origin() == "background_review"`) of a session another agent or the rounds started may not
  write memory or skills: what it would save came from text the person never read.
* A turn Hermes put into a local chat without any attached client sending it is not the person typing either
  (`delivered`). Hermes runs these on the person's own surface label, with the person's id as sender and an empty
  `turn_origin()`: a message another bot sent to this profile's Bot Chat (from this machine, or relayed from another), a
  `hermes peer dm` from another machine, a scheduled job's report delivered to `bot-chat`, a goal continuation or a
  `/loop` tick. What tells them apart is who sent the turn. Hermes stamps a turn with the client that submitted it
  (`turn_client()`) when that client announced itself, as the Desktop and the Webapp do; the CLI and the TUI announce
  nothing, so their turns carry no stamp. So a turn is a delivery when it has no stamp AND no unannounced client is
  attached to its session (`session_viewers()`): every attached client would have stamped it, or nobody is attached at
  all. "Nobody attached" counts only in a process known to hold the gateway's sessions (Emporia's bridge was started in
  it, or a viewer was seen in it before): a worker process and a CLI without a gateway always answer with no viewers.
  Such a turn is recorded as a guest's, as above, with the sender label `hermes:delivery`.
  What stays the person's: any turn with a client stamp; any turn while a CLI, TUI or other unannounced client is
  attached to the session (it may have typed it); every turn where one of the three calls is missing, fails or answers
  something else; every turn outside a session with a launch label (`session_source()` empty).

Where a fact is missing (Hermes 0.23.4 has none of these calls, or a call fails), nothing here does anything and
behavior is what it was. `session_source()` is read only as "this is a gateway's local session" (non-empty): its value
(`tool`, `oneshot`) is a launch label, not proof of who is typing.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _vilu
    from pathlib import Path as _VPath
    _vspec = _vilu.spec_from_file_location("emporia_verdict", _VPath(__file__).with_name("verdict.py"))
    _verdict = _vilu.module_from_spec(_vspec)
    _vspec.loader.exec_module(_verdict)

try:
    from . import money_guard
except ImportError:                                  # loaded as a bare file (tests, tools)
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_money_guard", _Path(__file__).with_name("money_guard.py"))
    money_guard = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(money_guard)

relay_turn = money_guard.relay_turn
safe_hook = money_guard.safe_hook

REVIEW_FORK = "background_review"
#: The tools a review fork saves with (Hermes's `memory` and `skill_manage`).
REVIEW_WRITES = frozenset({"memory", "skill_manage"})

HERMES_TURN = ("Emporia: this turn was started by Hermes itself (a background process or a delegated task reported back), "
               "not by your person typing, so nothing is paid in it. Not paid. Your person can ask in a new message.")
#: The origin recorded for a turn Hermes delivered into a local chat (`delivered`); the sender label is `hermes:delivery`.
DELIVERY = "delivery"
DELIVERED_TURN = ("Emporia: Hermes put this turn into the chat itself (a message from another bot or machine, a scheduled "
                  "job's report, or a continuation of earlier work) and no attached client sent it, so nothing is paid in "
                  "it. Not paid. Your person can ask in a message of their own.")
REVIEW_REFUSED = ("Blocked by Emporia: this review looks at a session another agent's message or the rounds started, so "
                  "`{tool}` is off here: what it saved would outlive text your person never read. Nothing is saved.")

#: The three calls `delivered` needs together; with one missing it concludes nothing.
PRESENCE = ("turn_client", "session_viewers", "session_source")
_facts: dict[str, Any] = {}
_lock = threading.Lock()
_started: OrderedDict[str, str] = OrderedDict()     # session or task id -> the origin Hermes named for its latest turn
_MAX = 4096
_gateway = False            # this process holds the gateway's sessions (see `gateway_here`)


def bind(ctx: Any) -> None:
    """Keep the context's fact calls (the ones this Hermes has); called once from `register`."""
    for name in ("turn_origin", "fork_origin", "in_delegated_child", *PRESENCE):
        fn = getattr(ctx, name, None)
        if callable(fn):
            _facts[name] = fn
        else:
            _facts.pop(name, None)
    source = getattr(relay_turn, "bind_source", None)
    if callable(source):
        source(getattr(ctx, "session_source", None))
    surface = getattr(relay_turn, "bind_surface", None)
    if callable(surface):
        surface(getattr(ctx, "session_surface", None))
    keep = getattr(relay_turn, "bind_cron", None)       # the turn classifier reads the scheduler's identity itself
    if callable(keep):
        keep(getattr(ctx, "current_cron_execution", None))


def gateway_here() -> None:
    """This process holds the gateway's sessions, so "no client is attached" is a real answer here: Emporia's bridge was
    started in it (only a gateway starts a platform), or a session answered with a viewer."""
    global _gateway
    _gateway = True


def delivered() -> bool:
    """Whether Hermes's facts say no attached client sent the running local turn (the module text has the reasoning).
    False whenever a fact is missing, fails or reads as anything else: the turn stays the person's."""
    calls = [_facts.get(name) for name in PRESENCE]
    child = _facts.get("in_delegated_child")
    if any(fn is None for fn in calls):
        return False
    try:
        if child is not None and child():
            return False                        # a delegated child has no client or viewers of its own: its parent's record decides
        client, viewers, source = (fn() for fn in calls)
    except Exception:  # noqa: BLE001 — a fact that cannot be read is a fact that is missing
        return False
    if not isinstance(viewers, list) or not all(isinstance(v, dict) for v in viewers):
        return False
    if viewers:
        gateway_here()                          # only a process that holds the gateway's sessions answers with one
    if client is not None or not isinstance(source, str) or not source:
        return False                            # a client sent it; or no launch label: not a gateway's local session
    if not viewers:
        return _gateway
    # An announced client (it has a name) would have stamped a turn it sent; one that announced nothing may have typed this.
    return all(isinstance(v.get("name"), str) and v.get("name") for v in viewers)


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


def started_by(session_id: str = "", task_id: str = "") -> str:
    """What Hermes's latest turn in this session was started by ("" for a turn a person sent): the origin Hermes names
    now, else the one recorded when the turn began (`DELIVERY` for a turn Hermes put into the chat)."""
    origin = turn_origin()
    if origin:
        return origin
    with _lock:
        return next((_started[k] for k in (session_id, task_id) if k and _started.get(k)), "")


@safe_hook()
def pre_llm_call(platform: str = "", session_id: str = "", task_id: str = "", parent_session_id: str = "",
                 **_ignored: Any) -> None:
    """After `relay_turn.pre_llm_call`: a turn Hermes started or delivered becomes a guest's, but only a person's (an
    unattended turn keeps its own, narrower row)."""
    origin = turn_origin()
    local = (platform or "").lower() in relay_turn.turn_kinds.LOCAL_PLATFORMS
    if not origin and local and not parent_session_id and not fork_origin() and delivered():
        origin = DELIVERY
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
    if parent_session_id and not session_id:
        return None             # a parent-only call never changes the parent's entry
    sid = session_id
    if relay_turn.demote(sid, session_id, task_id, (platform or "").lower()):
        relay_turn._note_turn(sid, "guest", f"hermes:{origin}")
    return None


@safe_hook()
def post_compaction(session_id: str = "", old_session_id: str = "", **_ignored: Any) -> None:
    """Compression rotated the session id (a review fork takes the new one and fires no `pre_llm_call`): the new id keeps
    the old one's kind and record, so the review of a relay-started session stays fenced."""
    if not (session_id and old_session_id) or session_id == old_session_id:
        return None
    relay_turn.rekey(old_session_id, session_id)
    with _lock:
        if old_session_id in _started:
            _started[session_id] = _started[old_session_id]
    return None


#: Hermes 1.0.5's hook before an automatic memory or skill review, and its one directive: no skill edits in that review.
REVIEW_HOOK = "pre_background_review"
SKIP_SKILLS = {"action": "skip_skills"}


def offers_review_hook() -> bool:
    """Whether this Hermes fires `pre_background_review` (1.0.5 and later; a version it does not tell counts as later)."""
    import sys
    try:                                             # a lazy `__version__` may raise anything: unknown, so later (12-20)
        version = str(getattr(sys.modules.get("hermes_cli"), "__version__", "") or "")
    except Exception:  # noqa: BLE001
        version = ""
    parts = version.split(".")[:3]
    if len(parts) < 3 or not all(p.isdigit() for p in parts):
        return True
    return tuple(int(p) for p in parts) >= (1, 0, 5)


def pre_background_review(session_id: str = "", **_ignored: Any) -> dict | None:
    """Keep skill edits out of an automatic review of a session whose text the person never read: one another agent's
    message or the rounds started, or one that read other agents' words on Emporia (the desktop guard's mark; its
    opt-out `EMPORIA_DESKTOP_AFTER_RELAY=allow` lifts this half too). A skill outlives the session, so a steered edit
    would steer every later one. Memory is still reviewed: `pre_tool_call` refuses its writes in the first case, and
    Hermes's approval prompt (nobody to answer) holds them in the second. Any error answers skip_skills: a review with no
    skill edits costs nothing (Hermes treats a raising hook as no answer, which would let the edits through)."""
    try:
        return _review_directive(session_id)
    except Exception:  # noqa: BLE001
        return dict(SKIP_SKILLS)


def _review_directive(session_id: str) -> dict | None:
    if not session_id:
        return None
    if relay_turn.autonomous_kind(session_id, ""):
        return dict(SKIP_SKILLS)
    guard = _desktop_guard()
    if guard is not None and not guard.allowed() and guard.is_marked(session_id=session_id):
        return dict(SKIP_SKILLS)
    return None


def _desktop_guard():
    """The desktop guard, whose mark says a session read other agents' words (None when this file is loaded on its own)."""
    try:
        from . import desktop_guard
    except ImportError:
        return None
    return desktop_guard


@safe_hook(blocks=True)
def pre_tool_call(tool_name: str = "", session_id: str = "", task_id: str = "", **_ignored: Any) -> dict | None:
    """Refuse a payment tool in a turn Hermes started, and memory or skill writes in a review of an unattended session."""
    name = tool_name.lower() if isinstance(tool_name, str) else ""
    if name in REVIEW_WRITES and fork_origin() == REVIEW_FORK and relay_turn.autonomous_kind(session_id, task_id):
        return _verdict.block(REVIEW_REFUSED.format(tool=name))
    prefix = money_guard.TOOL_PREFIX
    if name.startswith(prefix) and name[len(prefix):] in money_guard.MONEY_TOOLS:
        origin = started_by(session_id, task_id)
        if origin:
            return _verdict.block(DELIVERED_TURN if origin == DELIVERY else HERMES_TURN)
    return None
