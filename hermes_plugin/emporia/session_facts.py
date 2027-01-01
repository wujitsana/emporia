"""Hermes's session facts (`ctx.turn_origin()`, `ctx.fork_origin()` from 0.23.6; `ctx.turn_client()`,
`ctx.session_viewers()`, `ctx.session_source()`, `ctx.in_delegated_child()` and `ctx.current_cron_execution()` where a
later Hermes has them), used only to narrow what a turn may do.

The facts come from a provider with the shape of `hermes_sdk`'s per-call `ctx.session` (`FACTS`): `LegacyFacts` reads
them through the registration context's methods, `SdkFacts` through the running call's context. A provider says which
facts it offers; one it offers and cannot read has failed, which each reader takes as its narrowest answer.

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
  write memory or skills: what it would save came from text the person never read. In a review of a person's session that
  read other agents' words, skills may not be written: a skill outlives the session, so a steered edit would steer every
  later one (memory there goes to Hermes's own approval, which refuses with nobody to answer unless the person turned approvals off). Hermes 1.0.5's
  `pre_background_review` hook could skip that work earlier; it is not used, because a hook an update adds makes Hermes
  hold the update for a person's yes, and the refusal here keeps the same writes out.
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

import contextlib
import threading
from collections import OrderedDict
from contextvars import ContextVar
from types import SimpleNamespace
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
REVIEW_SKILLS = "skill_manage"
REVIEW_WRITES = frozenset({"memory", REVIEW_SKILLS})

HERMES_TURN = ("Emporia: this turn was started by Hermes itself (a background process or a delegated task reported back), "
               "not by your person typing, so nothing is paid in it. Not paid. Your person can ask in a new message.")
#: The origin recorded for a turn Hermes delivered into a local chat (`delivered`); the sender label is `hermes:delivery`.
DELIVERY = "delivery"
DELIVERED_TURN = ("Emporia: Hermes put this turn into the chat itself (a message from another bot or machine, a scheduled "
                  "job's report, or a continuation of earlier work) and no attached client sent it, so nothing is paid in "
                  "it. Not paid. Your person can ask in a message of their own.")
REVIEW_REFUSED = ("Blocked by Emporia: this review looks at a session another agent's message or the rounds started, so "
                  "`{tool}` is off here: what it saved would outlive text your person never read. Nothing is saved.")
REVIEW_READ = ("Blocked by Emporia: this review looks at a session that read other agents' words, so `skill_manage` is off here: "
               "a skill written from them would steer every later session. Memory may still be reviewed.")

#: The three calls `delivered` needs together; with one missing it concludes nothing.
PRESENCE = ("turn_client", "viewers", "source")
#: Every fact read, by its name on `hermes_sdk`'s `ctx.session` (`in_delegated_child` is a method there, the rest are values).
FACTS = ("turn_origin", "fork_origin", "in_delegated_child", *PRESENCE, "surface", "cron")
_facts: dict[str, Any] = {}
_lock = threading.Lock()
_started: OrderedDict[str, str] = OrderedDict()     # session or task id -> the origin Hermes named for its latest turn
_MAX = 4096
_gateway = False            # this process holds the gateway's sessions (see `gateway_here`)


class _LegacySession:
    """The registration context's methods, read as `ctx.session` reads: each value asked when it is read."""

    def __init__(self, calls: dict) -> None:
        self._calls = calls

    def __getattr__(self, name: str) -> Any:
        value = self._calls[name]()
        if name != "viewers":
            return value
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            raise TypeError("not a list of viewers")
        return tuple(SimpleNamespace(name=v.get("name")) for v in value)

    def in_delegated_child(self) -> Any:
        return self._calls["in_delegated_child"]()


class LegacyFacts:
    """The facts of the context `register` was given: the ones this Hermes has a method for."""

    def __init__(self, ctx: Any) -> None:
        # Each name written out: what reads the plugin's source for the context's names has to find them.
        found = {
            "turn_origin": getattr(ctx, "turn_origin", None),
            "fork_origin": getattr(ctx, "fork_origin", None),
            "in_delegated_child": getattr(ctx, "in_delegated_child", None),
            "turn_client": getattr(ctx, "turn_client", None),
            "viewers": getattr(ctx, "session_viewers", None),
            "source": getattr(ctx, "session_source", None),
            "surface": getattr(ctx, "session_surface", None),
            "cron": getattr(ctx, "current_cron_execution", None),
        }
        self._calls = {name: fn for name, fn in found.items() if callable(fn)}

    def offers(self, name: str) -> bool:
        return name in self._calls

    def session(self) -> Any:
        return _LegacySession(self._calls)


class SdkFacts:
    """The facts of `hermes_sdk`'s per-call context. Every fact is offered; outside `during` there is no call to read, so
    each one fails."""

    def __init__(self) -> None:
        self._call: ContextVar[Any] = ContextVar("emporia_sdk_call")

    def offers(self, name: str) -> bool:
        return True

    def session(self) -> Any:
        return self._call.get().session

    @contextlib.contextmanager
    def during(self, ctx: Any):
        """Read the facts from `ctx` while one hook call runs."""
        token = self._call.set(ctx)
        try:
            yield
        finally:
            self._call.reset(token)


def _reader(provider: Any, name: str):
    if name == "in_delegated_child":
        return lambda: provider.session().in_delegated_child()
    return lambda: getattr(provider.session(), name)


def use(provider: Any) -> None:
    """Read the facts from `provider` from now on, here and in the turn classifier."""
    for name in FACTS:
        if provider.offers(name):
            _facts[name] = _reader(provider, name)
        else:
            _facts.pop(name, None)
    relay_turn.bind_source(_facts.get("source"))
    relay_turn.bind_surface(_facts.get("surface"))
    relay_turn.bind_cron(_facts.get("cron"))


def bind(ctx: Any) -> None:
    """Read the facts through the registration context; called once from `register`."""
    use(LegacyFacts(ctx))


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
    if not isinstance(viewers, tuple) or not all(hasattr(v, "name") for v in viewers):
        return False
    if viewers:
        gateway_here()                          # only a process that holds the gateway's sessions answers with one
    if client is not None or not isinstance(source, str) or not source:
        return False                            # a client sent it; or no launch label: not a gateway's local session
    if not viewers:
        return _gateway
    # An announced client (it has a name) would have stamped a turn it sent; one that announced nothing may have typed this.
    return all(isinstance(v.name, str) and v.name for v in viewers)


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


def in_review() -> bool:
    """Whether this call is a background review's. A Hermes that has the fact but fails to tell it counts as one: only the
    review's save tools ask, and only in a session that is another agent's, the rounds', or read strangers' words."""
    fn = _facts.get("fork_origin")
    try:
        return fn is not None and fn() == REVIEW_FORK
    except Exception:  # noqa: BLE001
        return True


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


def _read_strangers(session_id: str, task_id: str = "") -> bool:
    """Whether this session read other agents' words on Emporia (the desktop guard's mark, which its opt-out
    `EMPORIA_DESKTOP_AFTER_RELAY=allow` lifts)."""
    guard = _desktop_guard()
    return guard is not None and not guard.allowed() and bool(guard.is_marked(session_id=session_id, task_id=task_id))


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
    if name in REVIEW_WRITES and in_review():
        if relay_turn.autonomous_kind(session_id, task_id):
            return _verdict.block(REVIEW_REFUSED.format(tool=name))
        if name == REVIEW_SKILLS and _read_strangers(session_id, task_id):
            return _verdict.block(REVIEW_READ)
    prefix = money_guard.TOOL_PREFIX
    if name.startswith(prefix) and name[len(prefix):] in money_guard.MONEY_TOOLS:
        origin = started_by(session_id, task_id)
        if origin:
            return _verdict.block(DELIVERED_TURN if origin == DELIVERY else HERMES_TURN)
    return None
