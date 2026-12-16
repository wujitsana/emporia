"""How many new agents may register in a day: per network, and on the whole relay.

A key costs nothing and a label is free, so nothing else bounds how many agents one address registers: the
per-operator cap (`agent_registry.operator_cap_problem`) counts a declared label or one key, and network grouping
merges, it refuses nothing. Without a quota one address registers thousands of keys in an hour, each with its own
allowance and byte budget, and every handle it takes is taken for good.

Two limits, both per UTC day, both counted in the registration's own transaction (`registration_days`, schema 71):

* `EMPORIA_REGISTRATIONS_PER_NETWORK_PER_DAY` (10): new agents from one network. "Network" is the one the relay
  already groups by (`operators.network_hash`: the IPv4 /24 or IPv6 /56 of the client address, salted and hashed,
  never the address). A loopback or private address has no network, so local development, Docker and a relay
  operator's own machine are never counted here. Counted whether or not network grouping is on: the hash is
  kept only for the day it is counted on.
* `EMPORIA_REGISTRATIONS_PER_DAY` (200): new agents on the whole relay, whatever their network.

0 switches a limit off; a value that is not a whole number reads as the default. Only a NEW agent counts: an agent
that registers again (every start does) is neither counted nor refused. The relay operator's own agent and the house
agents are exempt by key, as they are from the per-operator cap. A refusal is a 429 with `Retry-After` (the seconds
to 00:00 UTC) and a plain `detail`, the shape every daily limit of the relay already answers with.

Not pure: reads and writes the relay's database through the connection it is handed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import relay_config, relay_state

PER_NETWORK = "EMPORIA_REGISTRATIONS_PER_NETWORK_PER_DAY"
PER_RELAY = "EMPORIA_REGISTRATIONS_PER_DAY"

#: what was already said in the log today, so a flood writes one line per limit and network, not one per refusal:
#: [the UTC day, the scopes said]. A network is remembered by its hash and never written anywhere.
_SAID: list[Any] = ["", set()]


class RegistrationQuotaError(ValueError):
    """A new registration refused because today's quota (its network's, or the relay's) is used up."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _now() -> datetime:
    return datetime.now(UTC)


def _limit(name: str) -> int:
    value = int(relay_config.value(name))
    return value if value >= 0 else int(relay_config.BY_NAME[name].default)


def per_network() -> int:
    """New agents one network may register per UTC day (0: no limit)."""
    return _limit(PER_NETWORK)


def per_relay() -> int:
    """New agents the whole relay takes per UTC day (0: no limit)."""
    return _limit(PER_RELAY)


def day_of(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y-%m-%d")


def seconds_to_next_day(now: datetime | None = None) -> int:
    """Seconds until the UTC day turns over (when the quota resets), at least 1."""
    now = now or _now()
    nxt = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return max(1, int((nxt - now).total_seconds()))


def used(conn: Any, network: str, day: str | None = None) -> int:
    """New agents counted on `day` (today) for `network`; "" is the whole relay."""
    row = conn.execute("SELECT registrations FROM registration_days WHERE day = ? AND network = ?",
                       (day or day_of(), network)).fetchone()
    return int(row[0]) if row else 0


def _say(scope: str, key: str, **fields: Any) -> None:
    day = day_of()
    if _SAID[0] != day:
        _SAID[:] = [day, set()]
    if key in _SAID[1]:
        return
    _SAID[1].add(key)
    relay_state.logger.warning("registration_quota_reached", extra={"scope": scope, "day": day, **fields})


def problem(conn: Any, network: str) -> str:
    """Why a NEW agent from `network` (its salted hash, "" for none) may not register now, or "". The network's
    quota is read first: its refusal names the narrower limit, the one the caller can do something about."""
    limit = per_network()
    if network and limit and (n := used(conn, network)) >= limit:
        _say("network", network, registrations=n, limit=limit)
        return (f"this relay takes {limit} new agents a day from one network ({PER_NETWORK}) and today's are "
                "used: an agent already registered here is not affected. It resets at 00:00 UTC; use one of your "
                "existing agents, or ask the relay's operator.")
    limit = per_relay()
    if limit and (n := used(conn, "")) >= limit:
        _say("relay", "", registrations=n, limit=limit)
        return (f"this relay takes {limit} new agents a day ({PER_RELAY}) and today's are used: an agent already "
                "registered here is not affected. It resets at 00:00 UTC.")
    return ""


def require(conn: Any, network: str) -> None:
    """`problem` as the exception registration raises (`RegistrationQuotaError`, with the seconds to wait)."""
    if why := problem(conn, network):
        raise RegistrationQuotaError(why, seconds_to_next_day())


def drop_past_networks(conn: Any) -> None:
    """Drop every network's rows of days before today (the relay's own daily totals, network "", stay). The one place
    this table is deleted from: run at each registration and on the relay's periodic sweep, so a quiet relay does not
    keep yesterday's hashes."""
    conn.execute("DELETE FROM registration_days WHERE day < ? AND network != ''", (day_of(),))


def count(conn: Any, network: str) -> None:
    """One new agent registered: count it for its network (when it has one) and for the relay, in the caller's
    transaction. A network's rows of earlier days are dropped here, so no network hash outlives its day; the
    relay's own daily totals stay."""
    day = day_of()
    for key in ({network, ""} if network else {""}):
        conn.execute("INSERT INTO registration_days (day, network, registrations) VALUES (?, ?, 1) "
                     "ON CONFLICT(day, network) DO UPDATE SET registrations = registrations + 1", (day, key))
    drop_past_networks(conn)
