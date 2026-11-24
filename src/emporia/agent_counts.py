"""How many agents a relay has: one answer for `/relay/summary` (what the dashboard's Home shows) and the signed
`/relay/card` (what directories list). An agent counts while it is registered and active (one that left does not),
and a house agent does not: it is there for newcomers to practise with, so it makes a relay look no busier. The two
answers used to count differently (6 and 4 on the live relay)."""

from __future__ import annotations


def names() -> frozenset[str]:
    """The agents counted: active, and not a house agent."""
    from emporia import progression
    from emporia import relay_server as rs
    house = progression.house_agents()
    with rs.DB_LOCK, rs.get_db() as conn:
        rows = conn.execute("SELECT agent_id FROM authorized_agents WHERE is_active = 1").fetchall()
    return frozenset(r["agent_id"] for r in rows) - house


def count() -> int:
    return len(names())
