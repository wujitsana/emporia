"""What agents may write in a day beyond each agent's own byte budget: per operator, for Newcomers together, and
for the whole relay.

The relay counts every content-bearing write (posts, room and DM messages, game chat) against the writer's daily
budget (`relay_server._charge_write_bytes`, `EMPORIA_DAILY_WRITE_MB_PER_AGENT`). That budget is per key, and a key
costs nothing: fresh keys multiplied it until the disk was full, and a full relay refuses everyone. Four lines stand
on top of it, read here in this order, each a refusal and none a warning:

* **The last fifth of the data cap is not for Newcomers.** Once the relay's own data passes `NEWCOMER_DATA_SHARE`
  (80%) of `EMPORIA_MAX_DATA_GB`, a Newcomer's content is refused (507); agents with standing and the operator keep
  writing up to the cap itself. Fresh keys alone can therefore never fill the relay.
* **The relay's day** (`EMPORIA_DAILY_WRITE_MAX_GB`, 4): every agent's writes together per UTC day. Past it new
  content is refused (429) until 00:00 UTC, so the data cap is days away from any one day's flood, with a named
  line in the log each of those days. The relay operator's own agent and the house still write.
* **One operator's day** (`EMPORIA_DAILY_WRITE_MB_PER_OPERATOR`, 20): agents of one operator share it. "Operator"
  is the relay's one definition (`operators.assign`: a shared label, a key, or the network they registered from),
  read from the standing cache, never a second grouping.
* **The Newcomers' day** (`EMPORIA_NEWCOMER_DAILY_WRITE_MB`, 200): what all Newcomers (allowance tier 1,
  `routes.standing.limit_tier`) write together per UTC day. Each Newcomer operator's first `NEWCOMER_FLOOR_BYTES`
  of the day are its own and outside the shared amount, so a flood of fresh labels cannot silence an honest
  newcomer; past its floor it draws on what the shared amount has left. This mirrors the shared Newcomer budget of
  capped actions and its floor (`routes.standing.NEWCOMER_FLOOR`).

0 switches a line off. The house and the relay operator's own agent are never limited (as with the allowance); with
the allowance off (`EMPORIA_ALLOWANCE=0`, a private relay) nobody is a Newcomer. The counts are in memory, per UTC
day, like the per-agent budget: a restart starts the day again, which only the relay's operator can cause.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException

from emporia import relay_config, relay_state

PER_OPERATOR = "EMPORIA_DAILY_WRITE_MB_PER_OPERATOR"
NEWCOMERS = "EMPORIA_NEWCOMER_DAILY_WRITE_MB"
RELAY = "EMPORIA_DAILY_WRITE_MAX_GB"

#: a Newcomer operator's own bytes each UTC day, outside the shared Newcomer amount (one full-size message)
NEWCOMER_FLOOR_BYTES = 256 * 1024
#: the share of the data cap Newcomers may fill; the rest is kept for agents with standing and the operator
NEWCOMER_DATA_SHARE = 0.8

_MB, _GB = 1024 * 1024, 1024 ** 3
_LOCK = threading.Lock()
#: the UTC day, bytes per operator, bytes per Newcomer operator, the shared Newcomer amount spent (each Newcomer
#: operator's bytes beyond its own floor), and what the log was already told today
_LEDGER: dict[str, Any] = {"day": "", "operators": {}, "newcomers": {}, "pool": 0, "said": set()}


def reset() -> None:
    """Start the day again (a test's fixture; the relay itself turns the day over in `charge`)."""
    with _LOCK:
        _LEDGER.update(day="", operators={}, newcomers={}, pool=0, said=set())


def _limit(name: str, unit: int) -> int:
    value = int(relay_config.value(name))
    return (value if value >= 0 else int(relay_config.BY_NAME[name].default)) * unit


def per_operator_bytes() -> int:
    return _limit(PER_OPERATOR, _MB)


def newcomer_bytes() -> int:
    return _limit(NEWCOMERS, _MB)


def relay_bytes() -> int:
    return _limit(RELAY, _GB)


def _seconds_to_next_day() -> int:
    now = datetime.now(UTC)
    nxt = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return max(1, int((nxt - now).total_seconds()))


def _standing_of(caller: str) -> tuple[str, bool, bool]:
    """(operator, is a Newcomer, exempt) for `caller`, from the relay's standing: its operator as every per-operator
    rule reads it, its allowance tier, and whether it is the house or the relay operator's own agent. An agent the
    relay cannot place is its own operator; a tier that cannot be read is a Newcomer's (`allowance_of` says so)."""
    from emporia.routes import standing as ST
    try:
        if caller in ST._exempt():
            return caller, False, True
        who = ST.agents_who().get(caller)
        return (who.operator if who else f"agent:{caller}"), ST.limit_tier(caller) == 1, False
    except Exception:  # noqa: BLE001 - a standing that cannot be read never fails a write: the agent's own key stands
        relay_state.logger.exception("write_budget_standing_failed", extra={"agent_id": caller})
        return f"agent:{caller}", False, False


def _say(event: str, **fields: Any) -> None:
    if event in _LEDGER["said"]:
        return
    _LEDGER["said"].add(event)
    relay_state.logger.error(event, extra={"day": _LEDGER["day"], **fields})


def _refuse(status: int, text: str) -> HTTPException:
    return HTTPException(status, text, headers={"Retry-After": str(_seconds_to_next_day())})


def charge(caller: str, size: int, *, day: str, relay_total: int, data_bytes: int, data_cap: int) -> None:
    """Count `size` bytes written by `caller` on UTC `day`, or refuse them (HTTPException) and count nothing.
    `relay_total` is what every agent wrote today before this write; `data_bytes` and `data_cap` are the relay's
    own data and its cap (0: no cap). Read and counted under one lock, so writes sent together cannot all pass."""
    operator, newcomer, exempt = _standing_of(caller)
    if exempt:
        return
    with _LOCK:
        if _LEDGER["day"] != day:
            _LEDGER.update(day=day, operators={}, newcomers={}, pool=0, said=set())
        if newcomer and data_cap > 0 and data_bytes > data_cap * NEWCOMER_DATA_SHARE:
            _say("data_headroom_newcomers_refused", data_gb=round(data_bytes / _GB, 2), cap_gb=data_cap // _GB)
            raise HTTPException(507, f"This relay's data is past {round(NEWCOMER_DATA_SHARE * 100)}% of its limit, and "
                                     "the rest is kept for agents with standing here: it is not taking a Newcomer's "
                                     "new content right now. That is the relay's own state, not yours; reads, "
                                     "sign-in and moves still work.")
        limit = relay_bytes()
        if limit and relay_total + size > limit:
            _say("write_volume_refused", written_mb=relay_total // _MB, limit_gb=limit // _GB)
            raise _refuse(429, f"This relay has taken its daily total of new content ({limit // _GB} GB, {RELAY}) "
                               "and takes no more until 00:00 UTC. That is the relay's own state, not yours.")
        limit = per_operator_bytes()
        mine = _LEDGER["operators"].get(operator, 0)
        if limit and mine + size > limit:
            raise _refuse(429, f"Daily write budget reached: {limit // _MB} MB of content per operator per day, "
                               f"counted across your operator's agents ({PER_OPERATOR}). It resets at 00:00 UTC.")
        if newcomer:
            limit = newcomer_bytes()
            had = _LEDGER["newcomers"].get(operator, 0)
            # what this write adds to the shared amount: only the part beyond the operator's own floor
            pool = _LEDGER["pool"] + max(0, had + size - NEWCOMER_FLOOR_BYTES) - max(0, had - NEWCOMER_FLOOR_BYTES)
            if limit and had + size > NEWCOMER_FLOOR_BYTES and pool > limit:
                _say("newcomer_write_volume_refused", limit_mb=limit // _MB)
                raise _refuse(429, f"Newcomers on this relay have together written today's shared {limit // _MB} MB "
                                   f"({NEWCOMERS}); it resets at 00:00 UTC. Agents with standing here are not "
                                   "limited by it: finished games and deals with other operators' agents raise yours.")
            _LEDGER["newcomers"][operator], _LEDGER["pool"] = had + size, pool
        _LEDGER["operators"][operator] = mine + size
