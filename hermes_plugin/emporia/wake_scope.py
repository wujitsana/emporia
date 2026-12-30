"""What conversation woke a relay-started turn: kept in memory by the adapter, read by the turn hook.

`pre_llm_call` carries the turn's text and sender but not the notice's topic, so the adapter (which has the whole notice)
files the ids the relay's frame named here, and the hook finds them again by the text it is handed. The ids are the
frame's own fields, never anything a message said. They end up in the turn's entry in ``autonomy.json`` as ``scope``, which
`emporia.autonomy_reads` holds a stranger-started turn's reads to. No match, or two different matches, is an empty
scope with no proven waker: nothing private is then readable. Imports nothing from Emporia.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any

KEYS = ("threads", "rooms", "sessions", "posts", "topics", "agents")
#: A topic prefix (the adapter's `_TOPIC_RE`) and the scope list its id belongs in.
_TOPIC_KEY = {"session": "sessions", "dm": "agents", "room": "rooms", "agora": "topics", "post": "posts"}
RELAY_SENDER = "emporia:relay"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@#-]{0,127}")
_MAX, _TTL, _PREFIX, _PER_KEY = 256, 30 * 60, 240, 8
_lock = threading.Lock()
_seen: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()   # notice text start -> (when, scope)


def _ids(values: Any, key: str) -> list[str]:
    out = []
    for v in values if isinstance(values, list) else ():
        if isinstance(v, str) and _ID.fullmatch(v.strip()):
            v = v.strip()
            out.append(v.lower() if key == "agents" else re.split(r"[@#]", v, maxsplit=1)[0])
    return out


def scope_of(notice: dict[str, Any]) -> dict[str, Any]:
    """The scope of one bridge notice: its `scope` field (a bridge that sends one), the topic it is keyed by, and its sender."""
    found: dict[str, set[str]] = {k: set() for k in KEYS}
    raw = notice.get("scope")
    if isinstance(raw, dict):
        for key in KEYS:
            found[key].update(_ids(raw.get(key), key))
    topic = notice.get("topic")
    if isinstance(topic, str):
        head, _, ident = topic.partition(":")
        key = _TOPIC_KEY.get(head)
        if key and ident:
            found[key].update(_ids([ident], key))
    sender = str(notice.get("sender") or "")
    if sender and sender != RELAY_SENDER:
        found["agents"].update(_ids([sender], "agents"))
    out: dict[str, Any] = {k: sorted(v)[:_PER_KEY] for k, v in found.items() if v}
    # Who the bridge proved woke the agent (the sender's own signature checked on this machine): the only name a stranger
    # turn may open sealed messages for. Kept apart from `agents`, which is the relay frame's word.
    waker = notice.get("waker")
    # Carried exactly as proven, never folded here: a name that is not already one lowercase bare id is not a waker.
    who = waker.get("agent") if isinstance(waker, dict) else None
    if _proven(who):
        out["wakers"] = [who]
    # A first message from an agent with no pin yet: a key of its own, never `wakers`, so only a reader that knows the
    # narrower rule (that one message, by its signed nonce) opens anything for it.
    first = notice.get("first_sight")
    if isinstance(first, dict) and first.get("via") == "dm":
        agent, thread, nonce = first.get("agent"), first.get("ref"), first.get("nonce")
        if _proven(agent) and isinstance(thread, str) and _ID.fullmatch(thread) \
                and isinstance(nonce, str) and 0 < len(nonce) <= 128:
            out.pop("wakers", None)
            out["first_sight"] = {"agent": agent, "thread": thread, "nonce": nonce}
    return out


def _proven(who: Any) -> bool:
    return isinstance(who, str) and who == who.strip().lower() and "@" not in who and bool(_ID.fullmatch(who))


def remember(text: str, scope: dict[str, Any], now: float | None = None) -> None:
    """Keep this notice's scope under the start of its text (the adapter, as it hands the notice to Hermes)."""
    head = str(text or "").strip()[:_PREFIX]
    if not head:
        return
    now = time.time() if now is None else now
    with _lock:
        for k in [k for k, (at, _s) in _seen.items() if now - at > _TTL]:
            del _seen[k]
        _seen[head] = (now, scope)
        _seen.move_to_end(head)
        while len(_seen) > _MAX:
            _seen.popitem(last=False)


def for_turn(message: str, sender: str, now: float | None = None) -> dict[str, Any]:
    """The scope of the turn that `message` (its text) and `sender` started: what the one notice found in the text named; with
    no notice found, or two that disagree (a message quoting another notice), only the sender's own."""
    now = time.time() if now is None else now
    text = str(message or "")
    with _lock:
        hits = {json.dumps(s, sort_keys=True): s for head, (at, s) in _seen.items() if now - at <= _TTL and head in text}
    if len(hits) == 1:
        return next(iter(hits.values()))
    own = _ids([sender], "agents") if sender and sender != RELAY_SENDER else []
    return {"agents": own} if own else {}
