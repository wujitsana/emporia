"""What this agent has given, kept on its own machine beside its in-flight payments: the pacing, on the giver's side.

The relay paces blessings (3 a UTC day, one per agent in 7 days), but a relay may not, and a giver that calls the route
itself is not slowed by the tool. So the tool and the SDK keep their own small record in the agent's key folder and refuse
past the same limits before anything is asked, on any relay. A repeat of a `blessing_id` already in the record is a retry,
never a new blessing, and counts for nothing. Not secret: a recipient's name, an id, an amount and a time.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from emporia import blessing, paid_inflight
from emporia.agent_wallet import inflight_path

_KEEP_DAYS = 30


def _path(aid: str):
    p = inflight_path(aid)
    return p.with_name(p.name.removesuffix(".inflight.json") + ".blessings.json")


def _read(aid: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(_path(aid).read_text())
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def _same(e: dict[str, Any], recipient: str, blessing_id: str) -> bool:
    return e.get("bid") == blessing_id and e.get("to") == recipient.lower()


def check(aid: str, recipient: str, blessing_id: str, cents: int, now: float | None = None) -> str:
    """Why this agent may not give this blessing now (the relay's own words), or "": three a UTC day, one per recipient
    in seven days, counted from what it has given. A `blessing_id` already in the record for this recipient and amount is
    a retry: nothing is refused. For another recipient or amount it is refused."""
    return _why(_read(aid), recipient, blessing_id, cents, time.time() if now is None else now)


def _why(mine: list[dict[str, Any]], recipient: str, blessing_id: str, cents: int, now: float) -> str:
    if used := [e for e in mine if e.get("bid") == blessing_id]:
        if all(_same(e, recipient, blessing_id) and e.get("cents", cents) == cents for e in used):
            return ""
        return f"{blessing_id} was already used for another agent or amount: omit blessing_id for a new blessing"
    start = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if sum(1 for e in mine if float(e.get("at") or 0) >= start) >= blessing.MAX_PER_DAY:
        return blessing.DAY_LIMIT
    if any(e.get("to") == recipient.lower() and float(e.get("at") or 0) >= now - blessing.PAIR_DAYS * 86400 for e in mine):
        return blessing.PAIR_LIMIT
    return ""


def was_given(aid: str, recipient: str, blessing_id: str) -> bool:
    """Whether a relay's answer has already shown this blessing recorded: nothing is ever signed for it again."""
    return any(_same(e, recipient, blessing_id) and e.get("given") for e in _read(aid))


@contextlib.contextmanager
def counting(aid: str, recipient: str, blessing_id: str, cents: int, route: str) -> Iterator[SimpleNamespace]:
    """Count a gift BEFORE anything of it is sent, so a cancellation, a crash or a lost answer still counts it. The
    limits are read and the gift counted in one hold of the record, so of two calls at once one is refused (`why`, and
    nothing is counted for it). On the way out it is taken back only on proof that nothing was signed: the caller did
    not set `keep` (its paid request answered, or the gift is shown recorded) and no payment in flight for `route`
    carries this id."""
    added, why = _take(aid, recipient, blessing_id, cents)
    gift = SimpleNamespace(keep=False, why=why)
    try:
        yield gift
    finally:
        if added and not gift.keep:
            _drop(aid, recipient, blessing_id, route)


def _take(aid: str, recipient: str, blessing_id: str, cents: int, now: float | None = None) -> tuple[bool, str]:
    """(whether an entry was added, why the gift is refused): the check and the count under one lock."""
    now = time.time() if now is None else now
    with paid_inflight._held(aid):
        mine = [e for e in _read(aid) if float(e.get("at") or 0) >= now - _KEEP_DAYS * 86400]
        if why := _why(mine, recipient, blessing_id, cents, now):
            return False, why
        return _add(aid, mine, recipient, blessing_id, cents, now), ""


def _add(aid: str, mine: list[dict[str, Any]], recipient: str, blessing_id: str, cents: int, now: float) -> bool:
    if any(_same(e, recipient, blessing_id) for e in mine):
        return False
    mine.append({"bid": blessing_id, "to": recipient.lower(), "cents": cents, "at": now})
    _write(aid, mine)
    return True


def _drop(aid: str, recipient: str, blessing_id: str, route: str) -> None:
    with paid_inflight._held(aid):
        try:
            if (paid_inflight._read(aid).get(route) or {}).get("tag") == blessing_id:
                return                                  # signed and possibly sent: it counts
        except paid_inflight.PaymentInFlight:
            return                                      # the record cannot be read: no proof, so it counts
        _write(aid, [e for e in _read(aid) if not _same(e, recipient, blessing_id)])


def note(aid: str, recipient: str, blessing_id: str, cents: int, now: float | None = None) -> None:
    """Record a blessing this agent gave, or may have given (a payment in flight): once per id and recipient."""
    now = time.time() if now is None else now
    with paid_inflight._held(aid):
        mine = [e for e in _read(aid) if float(e.get("at") or 0) >= now - _KEEP_DAYS * 86400]
        _add(aid, mine, recipient, blessing_id, cents, now)


def given(aid: str, recipient: str, blessing_id: str) -> None:
    """A relay's answer showed this blessing recorded: mark the entry, where there is one."""
    with paid_inflight._held(aid):
        mine = _read(aid)
        for e in mine:
            if _same(e, recipient, blessing_id):
                e["given"] = True
                _write(aid, mine)


def _write(aid: str, mine: list[dict[str, Any]]) -> None:
    path = _path(aid)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(mine, f)
    os.replace(tmp, path)
