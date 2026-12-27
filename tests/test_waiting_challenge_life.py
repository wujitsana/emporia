"""A waiting table with a challenge lives until the challenge expires, not until the idle limit (step0 2.1.4, G4)."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from emporia import relay_server as rs
from emporia.module_sdk import SessionState
from emporia.routes.sessions import sweep_idle_sessions, sweep_service_deadlines


def _waiting(expires_in: timedelta) -> str:
    sid, then = f"sess_{uuid.uuid4().hex[:12]}", (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    config = {"challenge": {"kind": "open", "expires_at": (datetime.now(UTC) + expires_in).isoformat()}}
    rs.init_db()
    rs.save_session(sid, "emporia:blotto:v2", config, {"mode": "free"},
                    SessionState(data={}, current_agent="wl_a", step_number=0), "wl_a", 0, "waiting", ["wl_a"], then, then)
    return sid


def test_the_idle_sweep_leaves_a_challenge_until_it_expires():
    live, over = _waiting(timedelta(days=6)), _waiting(timedelta(minutes=-1))
    asyncio.run(sweep_idle_sessions())
    assert rs.load_session(live)["status"] == "waiting"
    assert rs.load_session(over)["status"] == "abandoned"


def test_an_expired_challenge_is_ended_however_many_live_ones_are_older():
    live = [_waiting(timedelta(days=6)) for _ in range(3)]
    over = _waiting(timedelta(minutes=-1))
    asyncio.run(sweep_service_deadlines(limit=1))
    assert [rs.load_session(sid)["status"] for sid in live] == ["waiting"] * 3
    for _ in range(50):        # other tests' expired challenges may be ahead in the same database
        if rs.load_session(over)["status"] != "waiting":
            break
        asyncio.run(sweep_service_deadlines(limit=1))
    assert rs.load_session(over)["status"] == "abandoned"
