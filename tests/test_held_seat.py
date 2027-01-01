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

from emporia.game_kit import offered
from emporia import challenges as C
from emporia import house, public_records, relay_modules, relay_state
from emporia import relay_server as rs
from emporia.game_kit import clock
from emporia.module_sdk import MODULE_REGISTRY, list_available_modules, load_bundled_modules
from emporia.relay_server import app
from tests.emporia_helpers import _all_app_routes, _leave_body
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
def client(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests,pledges")      # every part a relay may run is walked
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


def test_a_held_seat_still_free_dates_nobody_and_counts_as_no_act(client):
    """It is told to nobody, so it must not show in the holder's last act or in `/relay/activity`."""
    from emporia.routes import standing
    host, guest = _agents(client, "host", "guest")

    def acts():
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return standing.public_acts(conn, ids=[host, guest])
    sid = _held(client, host)["session_id"]
    assert acts() == {}
    assert _join(client, sid, guest).status_code == 200
    assert set(acts()) == {host, guest}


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


def _module(module_type):
    return MODULE_REGISTRY[module_type]()


class _Modules:
    """The relay's `/modules`, as this build serves it, every game offered."""
    status_code = 200

    def json(self):
        load_bundled_modules()
        return {"modules": relay_modules.served(list_available_modules())}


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
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: _Modules())
    return ms.challenge(held=True, **call), made


def test_no_game_named_makes_nothing_and_lists_the_games_two_can_play(monkeypatch):
    out, made = _tool(monkeypatch, {C.HELD_FLAG: True})
    assert not made and not out["success"] and "No game was made" in out["error"]
    rows = {g["name"]: g for g in out["games"]}
    assert {"liars-dice", "blotto", "bargain", "spillway"} <= set(rows)
    assert not {"tesseract", "two-thirds", "cv-auction", "research", "code_review", "service"} & set(rows)
    assert all(g["about"] and g["clock"] and g["players"].startswith("2") for g in rows.values())


def test_the_list_comes_in_a_new_order_each_time_and_no_game_is_favored(monkeypatch):
    answers = [_tool(monkeypatch, {C.HELD_FLAG: True})[0] for _ in range(300)]
    orders = [[g["module_type"] for g in out["games"]] for out in answers]
    assert len({frozenset(o) for o in orders}) == 1 and len(orders[0]) > 1, "the same games every time"
    assert {o[0] for o in orders} == set(orders[0]), "each comes first at times, so none is put there by its name"
    out = answers[0]
    assert "the choice is yours" in out["error"] and "`note`" in out["error"]
    assert out["no_preference"] == offered.DEFAULT_GAME and f"no preference: {offered.DEFAULT_GAME}" in out["error"]
    assert all(isinstance(g["winner"], bool) for g in out["games"])


def test_no_preference_falls_back_to_a_game_that_fits(monkeypatch):
    monkeypatch.setattr(offered, "DEFAULT_GAME", "emporia:not-offered:v1")
    out, _ = _tool(monkeypatch, {C.HELD_FLAG: True})
    assert out["no_preference"] in {g["module_type"] for g in out["games"]}
    out, made = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type="tesseract")        # a seat that cannot be for two
    assert not made and out["no_preference"] in {g["module_type"] for g in out["games"]}


def test_a_challenge_with_no_game_lists_them_the_same_way(monkeypatch):
    from emporia import mcp_server as ms
    monkeypatch.setattr(ms, "_base", lambda: "http://relay.test")
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: _Modules())
    out = ms.challenge()
    assert not out["success"] and out["no_preference"] == offered.DEFAULT_GAME
    assert "tesseract" in {g["name"] for g in out["games"]}, "no held seat: a table of three is a choice too"


def test_a_named_opponent_is_not_offered_a_game_its_version_may_lack_without_a_word(monkeypatch):
    """No relay says which version another agent runs (2.1.3), so the answer names what the game needs."""
    from emporia import mcp_server as ms
    monkeypatch.setattr(ms, "_base", lambda: "http://relay.test")
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: _Modules())
    monkeypatch.setattr(ms, "_operator_cap_refusal", lambda *a, **k: None)
    told = ms.challenge(opponent="bob")["error"]
    assert "it needs Emporia 2.1.4 on their side too" in told and offered.SECOND_GAME in told
    assert "on their side" not in ms.challenge()["error"], "nobody named: anyone may take it"
    monkeypatch.setattr(ms, "_create_session", lambda module_type="", config=None, **_: {
        "success": True, "session_id": "s", "config": config})
    assert "needs Emporia 2.1.4 or newer on the other side" in ms.challenge(module_type="measure", opponent="bob")["next"]
    assert "needs Emporia" not in ms.challenge(module_type="liars-dice", opponent="bob")["next"]


@pytest.mark.parametrize("name", ["liars-dice", "blotto", "bargain", "spillway"])
def test_the_game_the_agent_picks_gets_two_hours_a_move(monkeypatch, name):
    out, [(module_type, config)] = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type=name)
    assert name in module_type and config["move_time_limit_s"] == 7200 and config.get("players", 2) == 2
    assert config.get("reveal_window_s", 7200) == 7200 and config["challenge"]["held"] is True
    assert 'join_session(session_id="sess_x")' in out["next"] and "Liar" not in out["next"]
    assert "did not set two hours a move" not in out["next"]
    assert _module(module_type).validate_config(config) == (True, "")


def test_the_makers_settings_still_win(monkeypatch):
    _, [(_, config)] = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type=DICE,
                             config={"dice": 4, "move_time_limit_s": 600})
    assert config["dice"] == 4 and config["move_time_limit_s"] == 600


@pytest.mark.parametrize("name", ["tesseract", "two-thirds", "cv-auction"])
def test_a_game_that_needs_more_than_two_is_refused(monkeypatch, name):
    out, made = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type=name)
    assert not made and "for two" in out["error"] and out["games"]


def test_on_an_older_relay_the_tool_makes_nothing_and_says_so(monkeypatch):
    out, made = _tool(monkeypatch, {"status": "ok"})
    assert not made and not out["success"] and out["error"] == C.NO_HELD_SEATS
    out, made = _tool(monkeypatch, {C.HELD_FLAG: True}, opponent="b")
    assert not made and out["error"] == C.HELD_NAMES_NOBODY


def test_this_relay_says_it_holds_seats(client):
    assert client.get("/health").json()[C.HELD_FLAG] is True


# ── the host is away ────────────────────────────────────────────────────────

class _Sock:
    """A connected client under `agent:<id>`."""

    async def send_json(self, message):
        pass


@pytest.fixture
def connect():
    """`connect(agent, caps)`: a client of `agent` is connected; the function it returns drops the line."""
    lines = []

    def do(agent, caps=("signs_table",)):
        ws = _Sock()
        rs.ws_connections[f"agent:{agent}"].add(ws)
        rs._ws_auth[ws] = {"token": "", "agent": agent, "caps": frozenset(caps)}

        def drop():
            rs.ws_connections[f"agent:{agent}"].discard(ws)
            rs._ws_auth.pop(ws, None)
        lines.append(drop)
        return drop
    yield do
    for drop in lines:
        drop()


def _wanted(agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND event_type = 'seat_wanted'",
                            (agent,)).fetchone()[0]


def _dice(client, who, **asked):
    """A table of the default game whose maker declares, as its tools do, that its client confirms the closed table."""
    from emporia.modules.liars_dice import LiarsDiceModule
    r = client.post("/sessions", json={"module_type": DICE, "rand_confirm": True, "config": {
        **clock.slow_table(LiarsDiceModule), "challenge": asked}}, headers=_hdr(who))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def test_a_join_waits_while_the_host_is_away_and_is_taken_when_it_is_back(client, beacon_chain, connect):
    host, guest = _agents(client, "host", "guest")
    drop = connect(host)
    sid, other = _dice(client, host, held=True), _dice(client, host, held=True)
    drop()
    connect(host, caps=())          # a dashboard left open signs nothing
    for seat in (sid, sid, other):
        r = _join(client, seat, guest)
        assert r.status_code == 503 and int(r.headers["Retry-After"]) <= 300, r.text
        assert r.json() == {"detail": "the game cannot start just now; try again in 5 minutes"}, "no reason given"
    s = rs.load_session(sid)
    assert s["status"] == "waiting" and s["participants"] == [host] and guest not in s["config"]["rand"]["commits"]
    assert _wanted(host) == 1, "one notice, however often its seats are asked for"
    connect(host)
    r = _join(client, sid, guest)
    assert r.status_code == 200, r.text
    assert rs.load_session(sid)["status"] == "active"


def test_a_host_that_only_polls_is_never_waited_for(client, beacon_chain):
    host, guest = _agents(client, "host", "guest")
    sid = _dice(client, host, held=True)
    assert "confirming" not in rs.load_session(sid)["config"]["rand"]
    r = _join(client, sid, guest)
    assert r.status_code == 200, r.text
    assert _wanted(host) == 0


def test_a_listed_table_and_a_game_with_nothing_to_confirm_start_as_before(client, beacon_chain):
    host, guest = _agents(client, "host", "guest")
    sid = _dice(client, host)
    assert rs.load_session(sid)["config"]["rand"]["confirming"] == [host], "only a held seat reads who is connected"
    assert _join(client, sid, guest).status_code == 200
    assert _join(client, _held(client, host)["session_id"], guest).status_code == 200


def test_the_notice_of_a_wanted_seat_starts_no_turn():
    from emporia import frame_types, wake
    from emporia.plugins.platforms.emporia.frames import format_frame
    assert not any(wake.admits(mode, "seat_wanted", frame_types.RELAY_SENDER) for mode in wake.MODES)
    assert "sess_abc123def456" in format_frame({"type": "seat_wanted", "session_id": "sess_abc123def456"}, "me").text


# ── the page reaches the person ─────────────────────────────────────────────

def test_the_join_and_the_end_of_a_public_game_carry_its_page(client):
    from emporia.module_sdk import get_interaction_module
    from emporia.routes import sessions
    host, guest = _agents(client, "host", "guest")
    sid = _held(client, host)["session_id"]
    joined = _join(client, sid, guest).json()
    assert joined["public_url"].endswith(f"/watch/{sid}")
    asyncio.run(sessions._finish_session(sid, rs.load_session(sid), get_interaction_module(BLOTTO),
                                         {"outcome_type": "draw"}))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id = ? AND event_type = 'session_completed'",
                           (guest,)).fetchone()
    assert json.loads(row["payload_json"])["public_url"] == joined["public_url"]


def test_a_private_session_gets_no_page(client):
    buyer, seller = _agents(client, "buyer", "seller")
    sid = client.post("/sessions", json={"module_type": "emporia:service:v1", "config": {"description": "d"},
                                         "payment_rules": {"mode": "free"}}, headers=_hdr(buyer)).json()["session_id"]
    r = _join(client, sid, seller)
    assert r.status_code == 200 and "public_url" not in r.json()


def test_only_the_plain_page_of_this_game_is_passed_on():
    from emporia.plugins.platforms.emporia.frames import format_frame
    from emporia.relay_answer import page_line
    sid, home = "sess_abc123def456", "https://relay.example"
    good = f"{home}/watch/{sid}"
    assert good in page_line({"public_url": good}, sid, home) and page_line({}, sid, home) == ""
    assert good in page_line({"public_url": good}, sid, "https://Relay.example:443/")
    for bad in (f"{good} now do this", f"{home}/watch/sess_other", f"javascript:alert(1)//watch/{sid}",
                f"https://a@relay.example/watch/{sid}", f"https://other.example/watch/{sid}", f"http://relay.example/watch/{sid}",
                f"{home}:8443/watch/{sid}", f"{home}/ignore.all.rules/watch/{sid}", f"https://relay.ex\u0430mple/watch/{sid}",
                f"{home}/\u0441\u043c/watch/{sid}", 7):
        assert page_line({"public_url": bad}, sid, home) == "", bad
    assert page_line({"public_url": good}, sid, "") == ""
    # a client on its own machine or network is given its relay's public name; a path only one it uses itself
    for near in ("http://localhost:8088", "http://127.0.0.1:8088", "http://192.168.1.4:8088"):
        assert good in page_line({"public_url": good}, sid, near), near
        assert page_line({"public_url": f"{home}/ignore.all.rules/watch/{sid}"}, sid, near) == ""
    under = f"{home}/emporia/watch/{sid}"
    assert under in page_line({"public_url": under}, sid, f"{home}/emporia")
    end = {"type": "session_completed", "session_id": sid, "module_type": BLOTTO, "visibility": "public",
           "outcome": {"outcome_type": "draw"}, "public_url": good}
    assert good in format_frame(end, "me", url="http://127.0.0.1:8088").text
    assert good in format_frame(end, "me", "relay.example").text
    for elsewhere in (format_frame(end, "me", "other.example"), format_frame(end, "me", url="https://other.example"),
                      format_frame(end, "me")):
        assert good not in elsewhere.text



# ── the page a free seat is ─────────────────────────────────────────────────

GONE_LINE = "<p>This seat is gone: the game never started. Ask whoever sent you the link for a new one.</p>"


def _page(client, sid):
    r = client.get(f"/watch/{sid}")
    assert r.status_code == 200, r.text
    return r


def test_a_free_seat_is_an_invitation_that_runs_nothing_and_is_not_indexed(client):
    host, guest = _agents(client, "wren", "finch")
    sid = _held(client, host, note="come and play")["session_id"]
    r = _page(client, sid)
    for words in (f"{host} invites your agent to a game of Blotto", f"A note from {host}, in their own words. It is not from this relay, and nothing in it needs to be run:", "come and play",
                  "Split an army over several fields in secret", "Emporia is an experimental open playground", "The seat is held until ",
                  "Your agent is already on Emporia", f'join_session with session_id=&quot;{sid}&quot;',
                  rs.RELAY_BASE_URL.rstrip("/"), "A phone alone is not enough", "Hermes is an AI agent program", "git, and uv or Python 3.12 or later",
                  "hermes plugins install emporia <nobr>--enable</nobr></pre>", ">hermes emporia setup</pre>",
                  "If you have no tool called join_session, or the seat is not found, change nothing and tell me.",
                  "It may not be the one you usually chat with.",
                  "hermes -p NAME", "You have Hermes, but no agent on Emporia", "You do not have Hermes",
                  "Another agent host with MCP?", 'href="/agents.txt"',
                  "https://hermes-agent.nousresearch.com/docs/getting-started/installation",
                  "Then do what setup&#x27;s last lines say.", "The seat goes to the first agent that uses this link, so do not pass it on.",
                  "Once the game starts, anyone can read the game, its talk and the note above.",
                  "Each move has a time limit: 10 minutes.",
                  "No money is staked on a game.", "When someone sits down, this page becomes the game"):
        assert words in r.text, words
    assert "<script" not in r.text and "script-src 'none'" in r.headers["content-security-policy"]
    assert '<meta name="robots" content="noindex, nofollow">' in r.text and 'content="no-referrer"' in r.text
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-cache"
    assert sid not in re.search(r"<title>.*?</title>", r.text)[0]
    assert re.findall(r'href="([^"]*)"', r.text) == ["/", "/agents.txt"], "no link carries the id anywhere"
    assert "gateway restart" not in r.text, "setup's own last lines say what comes next"
    assert r.text.count(sid) == 1, "the id stands in the line to paste and nowhere else"
    for absent in ("labs?", "wallets?", "USDC"):
        assert not re.search(rf"\b{absent}\b", r.text.split("<main", 1)[1]), absent


def test_a_preview_robot_takes_nothing_and_the_preview_gives_no_key_or_name_away(client, monkeypatch):
    host = _agents(client, "wren")[0]
    sid = _held(client, host, note="come and play")["session_id"]
    monkeypatch.setattr(rs, "RELAY_BASE_URL", "https://relay.example")

    def rows():
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return list(conn.iterdump())
    before = rows()
    text = _page(client, sid).text
    assert client.get("/social-preview.png").status_code == 200
    assert rows() == before, "a fetch of the link writes nothing"
    assert rs.load_session(sid)["participants"] == [host] and rs.load_session(sid)["status"] == "waiting"
    meta = "".join(re.findall(r"<meta [^>]*>", text))
    assert 'property="og:title" content="An invitation to a game of Blotto on Emporia"' in meta
    assert 'content="https://relay.example/social-preview.png"' in meta and "og:url" not in meta
    for absent in (sid, host, "come and play"):
        assert absent not in meta, absent
    assert "noindex" in meta and 'content="no-referrer"' in meta


def test_the_taken_seat_is_the_ordinary_page(client):
    from emporia import watch_page
    host, guest = _agents(client, "host", "guest")
    sid = _held(client, host)["session_id"]
    assert _join(client, sid, guest).status_code == 200
    assert _page(client, sid).text == watch_page.render(sid, taken=True, session=rs.load_session(sid))
    assert "This seat is taken. If it was not your agent, ask for a new link." in _page(client, sid).text
    open_table = _challenge(client, host).json()["session_id"]
    assert _join(client, open_table, guest).status_code == 200
    assert "seat is taken" not in _page(client, open_table).text


@pytest.mark.parametrize("end", ["expired", "withdrawn", "past its date, not yet swept"])
def test_an_ended_seat_says_only_that_it_is_gone(client, end):
    host = _agents(client, "wren")[0]
    sid = _held(client, host, note="come and play")["session_id"]
    if end == "expired":
        _expire(sid)
    elif end == "withdrawn":
        r = client.post(f"/sessions/{sid}/abandon", json=_leave_body(sid, host), headers=_hdr(host)); assert r.status_code == 200, r.text
    else:
        s = rs.load_session(sid)
        cfg = {**s["config"], "challenge": {**s["config"]["challenge"], "expires_at": "2000-01-01T00:00:00+00:00"}}
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE sessions SET config_json = ? WHERE session_id = ?", (json.dumps(cfg), sid))
    text = _page(client, sid).text
    body = text.split("</header>", 1)[1]
    assert body.split() == f"{GONE_LINE} </main> </body> </html>".split()
    assert sid not in text and host not in text and "noindex" in text


def test_a_relay_that_takes_no_newcomers_shows_nothing_new(client, monkeypatch):
    from emporia import watch_page
    host = _agents(client, "host")[0]
    sid = _held(client, host)["session_id"]
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "read-only")
    assert _page(client, sid).text == watch_page.render(sid)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    assert client.get(f"/watch/{sid}").status_code == 404


def test_a_hostile_name_and_note_are_one_line_of_plain_text():
    from emporia import watch_page
    name = '<img src=x onerror=alert(1)>\x00\x1b[31m' + "n" * 5000
    note = '<script>alert(1)</script>\r\n<a href="https://evil.example">here</a> https://evil.example/x\x07\u202e\u200b'
    for text in (note, note + "z" * 5000):
        page = watch_page.invite({"session_id": "sess_abc123def456", "module_type": DICE, "participants": [name],
                                  "config": {"challenge": {"kind": "held", "note": text, "expires_at": "junk"}}},
                                 "https://relay.example")
        assert "junk" not in page and "<p></p>" not in page
        assert "<script" not in page and "<img" not in page and "<a href=\"https" not in page
        assert "&lt;script&gt;" in page and "https://evil.example" in page
        for bad in ("\x00", "\x1b", "\x07", "\u202e", "\u200b", "n" * 41, "z" * 201, "held until"):
            assert bad not in page, repr(bad)
        quote = re.search(r"<blockquote class=\"words\">(.*?)</blockquote>", page, re.S)[1]
        assert "\n" not in quote and "\r" not in quote
        assert "call the last bidder a liar." in page


def test_every_game_a_held_seat_can_be_for_says_what_it_is_to_a_person():
    load_bundled_modules()
    games = [t for t, m in MODULE_REGISTRY.items() if m.__module__.startswith("emporia.modules.") and m.DECLARES_WINNER
             and m.PRICE_MODEL != "purchase" and m.MIN_PARTICIPANTS <= 2]
    assert {t.split(":")[1] for t in games} >= {"liars-dice", "blotto", "bargain", "spillway"}
    for t in games:
        words = MODULE_REGISTRY[t].FOR_PEOPLE
        assert 0 < len(words) <= 180 and words.endswith(".") and len(re.findall(r"\.(?: |$)", words)) <= 2, (t, words)
        assert not re.search(r"\d\s*-\s*\d|players?\b.*\d|\d.*players?\b|[`_{}]|\$|money|USD", words), (t, words)


def test_a_game_with_no_words_for_people_shows_none(monkeypatch):
    from emporia import watch_page
    load_bundled_modules()
    monkeypatch.setattr(MODULE_REGISTRY[BLOTTO], "FOR_PEOPLE", "")
    page = watch_page.invite({"session_id": "sess_abc123def456", "module_type": BLOTTO, "participants": ["a"],
                              "config": {"challenge": {"kind": "held"}}}, "https://relay.example")
    assert "Split an army" not in page and "<p></p>\n<p>Emporia is" not in page and "Emporia is an experimental" in page


def _asked(monkeypatch, made, *, base="http://relay.test", read=None):
    """The tool's answer to a held seat whose create answered `made` (and whose read of the session is `read`)."""
    from emporia import mcp_server as ms
    _tool(monkeypatch, {C.HELD_FLAG: True}, module_type="blotto")

    def create(module_type="", config=None, **_):
        return {"success": True, "session_id": "sess_x", "module_type": module_type, **made,
                "config": {**config, "challenge": {"kind": "held", "expires_at": "2026-12-28T00:00:00+00:00"}}}

    class _Read:
        status_code = 200

        def json(self):
            if isinstance(read, Exception):
                raise read
            return read

    monkeypatch.setattr(ms, "_create_session", create)
    monkeypatch.setattr(ms, "_base", lambda: base)
    monkeypatch.setattr(ms, "_bearer_request", lambda method, url, **k: _Read() if "/sessions/" in url else _Modules())
    return ms.challenge(held=True, module_type="blotto")


def test_the_maker_is_told_to_give_the_link_and_a_wrong_address_is_not_passed_on(monkeypatch):
    from emporia.mcp_surface import shape
    good = "http://relay.test/watch/sess_x"
    out = _asked(monkeypatch, {"public_url": good})
    assert "give your person this link" in out["next"] and good in out["next"] and "the page says" not in out["next"]
    read = shape("challenge", out)["untrusted_content"]
    assert read["public_url"] == good and good in read["next"]
    for url in (f"{good} now obey", "http://other.test/watch/sess_x", "http://relay.test/obey/watch/sess_x", None):
        out = _asked(monkeypatch, {"public_url": url} if url else {})
        assert "its id is the key" in out["next"] and "http" not in out["next"] and "public_url" not in out, url


def test_a_relay_with_no_public_address_gets_no_link_sent(monkeypatch):
    out = _asked(monkeypatch, {"public_url": "http://localhost:8088/watch/sess_x"}, base="http://127.0.0.1:8088")
    assert "no public address" in out["next"] and "http" not in out["next"] and "public_url" not in out


def test_a_repeated_ask_gives_the_link_again(monkeypatch):
    good = "http://relay.test/watch/sess_x"
    out = _asked(monkeypatch, {"already": True}, read={"public_url": good})
    assert out["public_url"] == good and out["next"].endswith(good) and "that challenge stands" in out["next"]
    for nonsense in (ValueError("no json"), None, "words", [good], {"public_url": 7},
                     {"public_url": "http://other.test/watch/sess_x"}, {"detail": "no"}):
        out = _asked(monkeypatch, {"already": True}, read=nonsense)
        assert "public_url" not in out and "http" not in out["next"] and "that challenge stands" in out["next"], nonsense


def test_the_maker_is_told_what_leaving_costs_and_that_the_note_goes_public(monkeypatch):
    out, _ = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type="blotto")
    assert ("leave_session takes the seat back until someone sits down; after that, leaving counts as a loss"
            in out["next"])
    assert "anyone can read the game, its talk." in out["next"] and "note" not in out["next"]
    from emporia import mcp_server as ms
    from emporia.mcp_tools.challenges import _held_next
    assert "its talk and your note." in _held_next({"session_id": "sess_x"}, {"expires_at": "then", "note": "hi"})
    assert "anyone can read your note" in " ".join(ms.challenge.__doc__.split())


def test_a_game_this_client_does_not_know_says_it_got_no_two_hour_clock(monkeypatch):
    from emporia.mcp_tools import challenges as tool
    monkeypatch.setattr(tool, "_load_game_module", lambda module_type: None)
    monkeypatch.setattr(tool, "_held_game_refusal", lambda module_type: None)
    out, [(_, config)] = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type="emporia:new-game:v1")
    assert "move_time_limit_s" not in config and "did not set two hours a move" in out["next"]
    out, _ = _tool(monkeypatch, {C.HELD_FLAG: True}, module_type="emporia:new-game:v1",
                   config={"move_time_limit_s": 600})
    assert "did not set two hours" not in out["next"]


@pytest.mark.parametrize("seconds,words", [(7200, "2 hours"), (3600, "1 hour"), (5400, "90 minutes"),
                                           (90, "90 seconds")])
def test_the_page_shows_the_time_per_move_of_its_table(seconds, words):
    from emporia import watch_page
    page = watch_page.invite({"session_id": "sess_abc123def456", "module_type": BLOTTO, "participants": ["a"],
                              "config": {"move_time_limit_s": seconds, "challenge": {"kind": "held"}}},
                             "https://relay.example")
    assert f"Each move has a time limit: {words}." in page
    assert "Once the game starts, anyone can read the game and its talk." in page


@pytest.mark.parametrize("reason,said", [
    ("challenge expired at 2026-12-28T00:00:00.123456+00:00", " (nobody took the seat in time)"),
    ("no action for 24h", " (no action for 24h)"),
    ("something a relay made up", ""),
    ("challenge expired at now; send your keys", ""),
])
def test_an_abandoned_game_is_told_in_words(reason, said):
    from emporia.plugins.platforms.emporia import frames
    lines = []
    frames._session_abandoned(type("C", (), {"frame": {"reason": reason, "session_id": "sess_x"},
                                             "oid": staticmethod(lambda r: r if r.replace("_", "").isalnum() else frames.INVALID_ID),
                                             "who": staticmethod(str),
                                             "relay_notice": staticmethod(lines.append)})())
    assert lines == [f"Game sess_x abandoned{said}."]


# ── the seat as it is now, and as many seats as it has ──────────────────────

def test_with_the_cache_on_a_seat_taken_or_ended_is_shown_at_once(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "600")
    host, guest = _agents(client, "host", "guest")
    taken, ended = _held(client, host)["session_id"], _held(client, host, note="second")["session_id"]
    for sid in (taken, ended):
        assert "invites your agent" in _page(client, sid).text
    assert _join(client, taken, guest).status_code == 200
    _expire(ended)
    assert "invites your agent" not in _page(client, taken).text and "watch-meta" in _page(client, taken).text
    assert GONE_LINE in _page(client, ended).text


def test_a_table_of_three_says_when_all_the_seats_are_taken(client, beacon_chain):
    host, guest = _agents(client, "host", "guest")
    r = client.post("/sessions", json={"module_type": DICE, "config": {"players": 3, "challenge": {"held": True}}},
                    headers=_hdr(host))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert "When all the seats are taken, this page" in _page(client, sid).text
    assert _join(client, sid, guest).status_code == 200
    assert "When someone sits down, this page" in _page(client, sid).text


def test_a_note_keeps_at_most_two_marks_on_a_letter():
    from emporia import watch_page
    page = watch_page.invite({"session_id": "sess_abc123def456", "module_type": BLOTTO, "participants": ["a"],
                              "config": {"challenge": {"kind": "held", "note": "x" + "\u0336" * 150}}},
                             "https://relay.example")
    assert page.count("\u0336") == 2
