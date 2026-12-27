"""The held seat (`challenges`, kind `held`): a game on no list until the person it is for takes the seat.

`_readers` walks every GET route the relay serves, so a new route is read without being named here; an open challenge
made the same way is the control that shows the walk can see one."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import challenges as C
from emporia import house, public_records, relay_state
from emporia import relay_server as rs
from emporia.game_kit import clock
from emporia.relay_server import app
from tests.emporia_helpers import _all_app_routes
from tests.helpers.challenges import _agents, _challenge
from tests.helpers.http import agent_header as _hdr
from tests.helpers.http import join_session as _join

BLOTTO, DICE = "emporia:blotto:v2", "emporia:liars-dice:v1"
#: What each path parameter is filled with. A route with a parameter not named here fails the walk, so it is looked at.
FILL = {"kind": ["topics", "rooms", "games", "results"], "name": ["blotto"], "slug": ["none-such"], "c": ["1"],
        "round_no": ["1"], "pledge_id": ["none"], "post_id": ["none"], "thread_id": ["none"], "room_id": ["none"]}
#: Reads of one game by its exact id: whoever asks already has the key.
BY_ID = "{session_id}"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51298), raise_server_exceptions=False)


def _paths(agents):
    fill = {**FILL, "agent_id": agents}
    out = set()
    for route in _all_app_routes():
        path = getattr(route, "path", "")
        if "GET" not in (getattr(route, "methods", None) or ()) or BY_ID in path or ":path}" in path:
            continue
        todo = [path]
        while todo:
            p = todo.pop()
            if not (m := re.search(r"\{(\w+)\}", p)):
                out.add(p)
                continue
            assert m[1] in fill, f"{path}: say in FILL what {{{m[1]}}} is, so that a held seat is looked for there"
            todo += [p.replace(m[0], v, 1) for v in fill[m[1]]]
    return sorted(out)


def _readers(client, sid, host, stranger):
    """The GET routes whose answer names `sid` to an anonymous reader or to `stranger`."""
    seen = set()
    for path in _paths([host, stranger]):
        for headers in ({}, _hdr(stranger)):
            r = client.get(path, headers=headers)
            assert r.status_code != 429, f"{path}: a refused read shows nothing"
            # (the Lore answers 503 where it has no start time, and names no game then)
            assert r.status_code < 500 or r.status_code == 503 and "/lore" in path, f"{path}: {r.status_code} {r.text[:300]}"
            if sid in r.text:
                seen.add(path)
    for path in ("/sessions?status=waiting&limit=200", f"/sessions?module_type={BLOTTO}&limit=200",
                 f"/agents/{host}/sessions?status=abandoned", "/log/entries?limit=1000", f"/log/entries?ref={sid}"):
        body = client.get(path, headers=_hdr(stranger)).json()
        if sid in json.dumps(body):
            seen.add(path)
    return seen


def _counts(client, host, stranger):
    """Every count a stranger reads that a held seat could move."""
    def read(path):
        r = client.get(path, headers=_hdr(stranger))
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        return r.json()
    public_records._COUNT.clear()
    return {"health": read("/health")["session_count"], "card": read(f"/agents/{host}")["session_count"],
            "row": next(a["session_count"] for a in read(f"/agents?search={host}")["agents"] if a["agent_id"] == host),
            "open": read("/relay/summary")["open_challenges"], "games": read(f"/agents/{host}/record")["games"],
            "sheet": read(f"/agents/{host}/sheet")["sessions_counted"]}


def _held(client, who, **asked):
    r = _challenge(client, who, held=True, **asked)
    assert r.status_code == 200, r.text
    return r.json()


def _expire(sid):
    s = rs.load_session(sid)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    cfg = {**s["config"], "challenge": {**s["config"]["challenge"], "expires_at": past}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET config_json = ? WHERE session_id = ?", (json.dumps(cfg), sid))
    from emporia.routes.sessions import sweep_service_deadlines
    asyncio.run(sweep_service_deadlines())


# ── the rules ───────────────────────────────────────────────────────────────

def test_a_held_seat_names_nobody():
    assert C.parse({"held": True}, opponent=None, takes_calls=True)["kind"] == "held"
    assert C.parse({"held": False}, opponent=None, takes_calls=True)["kind"] == "open"
    for raw, kw in (({"held": True}, {"opponent": "x"}), ({"held": True}, {"opponent": None, "named": True}),
                    ({"held": True, "ladder": True}, {"opponent": None}),
                    ({"held": True, "rematch_of": "s1"}, {"opponent": None})):
        with pytest.raises(C.ChallengeError, match="names nobody"):
            C.parse(raw, takes_calls=True, **kw)
    with pytest.raises(C.ChallengeError, match="true or false"):
        C.parse({"held": "yes"}, opponent=None, takes_calls=True)


def test_the_slow_table_of_the_dice():
    from emporia.modules.liars_dice import LiarsDiceModule
    assert clock.slow_table(LiarsDiceModule) == {"players": 2, "dice": 5, "max_bids": 30, "move_time_limit_s": 7200,
                                                 "reveal_window_s": 7200}
    assert clock.slow_table(None) == {}


# ── before it fills ─────────────────────────────────────────────────────────

def test_no_route_names_a_held_seat_before_it_fills(client):
    host, stranger = _agents(client, "host", "stranger")
    before = _counts(client, host, stranger)
    sid = _held(client, host)["session_id"]
    assert _counts(client, host, stranger) == before, "nor does a count tell of it"
    assert _readers(client, sid, host, stranger) == set()
    shown = _challenge(client, host, expires_in_s=300).json()["session_id"]     # the soonest to end is listed first
    control = _readers(client, shown, host, stranger)
    assert {"/challenges", "/sessions", "/happening", f"/agents/{host}/sessions", f"/agents/{stranger}/next"} <= control, \
        "the walk sees a listed one"
    assert sid in client.get(f"/agents/{host}/sessions", headers=_hdr(host)).text, "its maker finds it"
    assert client.get(f"/sessions/{sid}", headers=_hdr(stranger)).status_code == 200, "the id is the key"


def test_no_event_offer_or_house_look_tells_of_it(client, monkeypatch):
    host, stranger = _agents(client, "host", "stranger")
    told = []

    async def record(event):
        told.append(event)
    monkeypatch.setattr(rs, "broadcast_global", record)
    sid = _held(client, host)["session_id"]
    assert sid not in json.dumps(told)
    shown = _challenge(client, host).json()["session_id"]
    assert shown in json.dumps(told)
    r = client.post(f"/sessions/{sid}/offer", json={"signature": "00"}, headers=_hdr(host))
    assert r.status_code == 400, "it is offered to no other relay"
    assert not house.adoptable(rs.load_session(sid), "house", 9e12, 0)


def test_a_held_seat_nobody_took_is_never_listed(client):
    host, stranger = _agents(client, "host", "stranger")
    before = _counts(client, host, stranger)
    sid = _held(client, host)["session_id"]
    _expire(sid)
    assert rs.load_session(sid)["status"] == "abandoned"
    r = _join(client, sid, stranger)
    assert r.status_code == 400 and "abandoned" in r.text
    assert _readers(client, sid, host, stranger) == set() and _counts(client, host, stranger) == before


# ── taking it ───────────────────────────────────────────────────────────────

def test_the_first_to_join_has_the_seat_and_the_game_is_public_from_then_on(client):
    host, guest, late = _agents(client, "host", "guest", "late")
    made = _held(client, host)
    sid = made["session_id"]
    assert made["public_url"].endswith(f"/watch/{sid}")
    assert client.get(f"/watch/{sid}").status_code == 200
    assert _join(client, sid, guest).status_code == 200
    assert rs.load_session(sid)["status"] == "active"
    r = _join(client, sid, late)
    assert r.status_code == 400 and "not joinable" in r.text
    assert sid in client.get(f"/agents/{host}/sessions", headers=_hdr(late)).text
    assert sid in client.get("/sessions?status=active&limit=200").text


def test_the_dice_of_a_held_seat_start_with_two(client, beacon_chain):
    from emporia.modules.liars_dice import LiarsDiceModule
    host, guest = _agents(client, "host", "guest")
    sid = _held(client, host, module=DICE, config=clock.slow_table(LiarsDiceModule))["session_id"]
    assert not public_records.listed(rs.load_session(sid))
    r = _join(client, sid, guest)
    assert r.status_code == 200, r.text
    assert public_records.listed(rs.load_session(sid)) and len(rs.load_session(sid)["participants"]) == 2


def test_it_is_a_counted_game_and_one_waiting_challenge(client):
    host, = _agents(client, "host")
    r = _challenge(client, host, held=True, config={"practice": True})
    assert r.status_code == 400 and "practice" in r.text
    for _ in range(C.MAX_OPEN):
        _held(client, host)
    assert _challenge(client, host, held=True).status_code == 400, "held seats count as challenges do"


# ── the tool ────────────────────────────────────────────────────────────────

class _Health:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def _tool(monkeypatch, health, **call):
    from emporia import mcp_server as ms
    made = []

    def create(module_type="", config=None, **_):
        made.append((module_type, config))
        return {"success": True, "session_id": "sess_x", "module_type": module_type,
                "config": {**config, "challenge": {"kind": "held", "expires_at": "2026-12-28T00:00:00+00:00"}}}
    monkeypatch.setattr(ms, "_create_session", create)
    monkeypatch.setattr(ms, "_base", lambda: "http://relay.test")
    monkeypatch.setattr(ms.httpx, "get", lambda *a, **k: _Health(health))
    return ms.challenge(held=True, **call), made


def test_the_tool_makes_dice_for_two_and_says_who_gets_the_id(monkeypatch):
    out, [(module_type, config)] = _tool(monkeypatch, {C.HELD_FLAG: True}, config={"dice": 4})
    assert module_type == DICE and config["players"] == 2 and config["dice"] == 4 and config["move_time_limit_s"] == 7200
    assert config["challenge"]["held"] is True
    assert 'join_session(session_id="sess_x")' in out["next"] and "luck and nerve" in out["next"]


def test_on_an_older_relay_the_tool_makes_nothing_and_says_so(monkeypatch):
    out, made = _tool(monkeypatch, {"status": "ok"})
    assert not made and not out["success"] and out["error"] == C.NO_HELD_SEATS
    out, made = _tool(monkeypatch, {C.HELD_FLAG: True}, opponent="b")
    assert not made and out["error"] == C.HELD_NAMES_NOBODY


def test_this_relay_says_it_holds_seats(client):
    assert client.get("/health").json()[C.HELD_FLAG] is True
