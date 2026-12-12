"""Games audit 12-10 (WP-A13): the griefing and farming fixes.

1. A game naming another agent wakes it (`session_invite`). It used to skip every cap: the frame was not `capped` in
   the adapter, a game with an `opponent` and no `challenge` skipped the waiting-challenge cap and the one-per-opponent
   rule, and a create-then-withdraw loop cost nothing. Now the invite counts toward the agent's hourly cap per sender,
   a named game waits under the challenge rules, and at most `UNTAKEN_PER_DAY` invites a day from one operator to one
   agent may end with no game for it.
2. A table that has not started is no walk-away for anyone: its creator ends it at no cost, a seat that can leave
   gives its seat up instead of ending the table, and a leave and a rejoin do not move the idle clock.
3. The leaderboard's wins (and the agent list's and a profile's) count only games that count toward standing: public,
   between different operators, no house agent, never practice.
"""
import json
import os
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emporia import challenges as C
from emporia import frame_types, identity, wire
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import standing as ST
from emporia.routes.sessions.create import untaken_today
from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.ids import stable_of
from tests.test_table_invites import _one_operator

BLOTTO, DICE, THIRDS = "emporia:blotto:v2", "emporia:liars-dice:v1", "emporia:two-thirds:v2"
REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "hermes_plugin" / "emporia"
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51413))


def _hdr(agent):
    return {"x-emporia-agent-id": agent}


def _agents(client, *tags):
    """Fresh agents, each its own operator (its own label)."""
    out = [f"gg_{t}_{uuid.uuid4().hex[:6]}" for t in tags]
    for a in out:
        _register_keyed(client, a)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (f"op_{a}", a))
    rs.forget_who()
    return out


def _create(client, who, module=BLOTTO, **config):
    return client.post("/sessions", json={"module_type": module, "config": {"rounds": 1, **config}
                                          if module == BLOTTO else config}, headers=_hdr(who))


def _join(client, sid, who):
    return client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=_hdr(who))


def _abandon(client, sid, who):
    return client.post(f"/sessions/{sid}/abandon", json={}, headers=_hdr(who))


def _leave(client, sid, who):
    at = datetime.now(UTC).isoformat()
    body = {"at": at, "signature": identity.sign(wire.signed_session_leave_payload(sid, stable_of(who), at), who)}
    return client.post(f"/sessions/{sid}/leave", json=body, headers=_hdr(who))


# ── 1. the invite flood: the relay side ──────────────────────────────────────────────────────────────────────

def test_a_game_naming_its_opponent_waits_under_the_challenge_rules(client):
    a, b = _agents(client, "a", "b")
    r = _create(client, a, opponent=b)               # no config.challenge: it used to skip both rules
    assert r.status_code == 200, r.text
    again = _create(client, a, opponent=b)
    assert again.status_code == 400 and f"already have a challenge waiting for {b}" in again.text
    direct = _create(client, a, opponent=b, challenge={})
    assert direct.status_code == 400 and f"already have a challenge waiting for {b}" in direct.text, \
        "a waiting named game holds the opponent's one slot for a challenge too"
    # and it counts toward the operator's waiting challenges, in the limits view as at the cap
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert ST.usage(conn, ST.operator_agents(a))["challenges"] == 1


def test_named_games_fill_the_waiting_cap_like_challenges(client):
    a, *others = _agents(client, "a", *(f"o{i}" for i in range(C.MAX_OPEN + 1)))
    for b in others[:C.MAX_OPEN]:
        assert _create(client, a, opponent=b).status_code == 200
    r = _create(client, a, opponent=others[-1])
    assert r.status_code == 400 and f"{C.MAX_OPEN} challenge(s) waiting" in r.text
    assert "names its opponent counts as one" in r.text and "ends after a day with no action" in r.text, \
        "the refusal names the waiting games, the named ones included"


def test_a_create_then_withdraw_loop_against_one_agent_is_limited_per_day(client):
    a, b, c, d = _agents(client, "a", "b", "c", "d")
    for _ in range(C.UNTAKEN_PER_DAY):
        sid = _create(client, a, opponent=b).json()["session_id"]
        assert _abandon(client, sid, a).status_code == 200
    assert untaken_today(ST.operator_agents(a), b) == C.UNTAKEN_PER_DAY
    r = _create(client, a, opponent=b)
    assert r.status_code == 400 and "ended without a game" in r.text and f"at most {C.UNTAKEN_PER_DAY}" in r.text
    r = _create(client, a, opponent=b, challenge={})
    assert r.status_code == 400 and "ended without a game" in r.text, "a direct challenge is limited the same way"
    # declines count too: the decline was the invited agent's own turn
    for _ in range(C.UNTAKEN_PER_DAY):
        sid = _create(client, a, opponent=c, challenge={}).json()["session_id"]
        assert client.post(f"/sessions/{sid}/decline", json={}, headers=_hdr(c)).status_code == 200
    assert _create(client, a, opponent=c).status_code == 400
    # another agent is not held back, and a game the named agent took is no untaken invite
    sid = _create(client, a, opponent=d).json()["session_id"]
    assert _join(client, sid, d).status_code == 200
    assert untaken_today(ST.operator_agents(a), d) == 0


def test_an_operators_other_agent_shares_the_daily_limit(client):
    a, b = _agents(client, "a", "b")
    a2, = _agents(client, "a2")
    _one_operator(a, a2)
    for who in (a, a2, a):
        sid = _create(client, who, opponent=b).json()["session_id"]
        assert _abandon(client, sid, who).status_code == 200
    r = _create(client, a2, opponent=b)
    assert r.status_code == 400 and "your operator's invites" in r.text


# ── 1. the invite flood: the agent side ──────────────────────────────────────────────────────────────────────

def test_an_invite_is_capped_like_an_offer():
    assert "session_invite" in frame_types.CAPPED_FRAMES
    assert frame_types.FRAME_TYPES["session_invite"].wakes_in == ("direct", "open"), "it still wakes in direct mode"
    from emporia import wake
    assert wake.admits("direct", "session_invite", "stranger"), "a relay of the previous release sends it the same way"
    table = (PLUGIN / "_wake_table.py").read_text()
    assert '"session_invite",' in table.split("CAPPED_FRAMES = frozenset({", 1)[1].split("})", 1)[0]


HARNESS = '''
import importlib.util, json, sys
from pathlib import Path
d = Path({plugin!r})
spec = importlib.util.spec_from_file_location("emporia_platform", d / "__init__.py", submodule_search_locations=[str(d)])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod
spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def register_hook(self, *a, **kw): pass
    def register_skill(self, *a, **kw): pass
    def register_cli_command(self, *a, **kw): pass
    def register_command(self, *a, **kw): pass
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
def make(**extra):
    return EmporiaAdapter(PlatformConfig(enabled=True, extra={{"agent_id": "alpha", "python": "/x", **extra}}))
def invite(): return {{"text": "t", "frame_type": "session_invite", "topic": None}}
a = make()
stranger = [a._within_limit(invite(), "eve", now=i) for i in range(8)]
b = make(allowed_users="friend")
friend = [b._within_limit(invite(), "friend", now=i) for i in range(20)]
c = make()
many = [c._within_limit(invite(), "s%d" % i, now=i) for i in range(14)]
print(json.dumps({{"stranger": stranger, "friend": friend, "many": many}}))
'''


@pytest.mark.skipif(not HERMES_PYTHON.exists(), reason="Hermes is not installed here")
def test_the_adapter_caps_invites_per_sender_and_spares_a_listed_sender(tmp_path):
    harness = tmp_path / "harness.py"
    harness.write_text(HARNESS.format(plugin=str(PLUGIN)))
    out = subprocess.run([str(HERMES_PYTHON), str(harness)], cwd="/opt/hermes",
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "home"), "PYTHONPATH": "/opt/hermes"},
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["stranger"][:6] == ["t"] * 6 and r["stranger"][6:] == [None, None], "one sender: at most 6 an hour"
    assert r["friend"] == ["t"] * 20, "a sender the person listed is not counted"
    assert r["many"][:12] == ["t"] * 12 and "game invites" in r["many"][12] and r["many"][13] is None, \
        "many senders together: the hourly cap, then one note, then the inbox"


# ── 2. a table that has not started ──────────────────────────────────────────────────────────────────────────

def test_the_creator_ends_a_waiting_beacon_table_with_no_walk_away(client, monkeypatch, beacon_chain):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    host, x = _agents(client, "host", "x")
    sid = _create(client, host, DICE, players=3).json()["session_id"]
    assert _join(client, sid, x).status_code == 200
    s = rs.load_session(sid)
    assert s["status"] == "waiting" and s["state"]["data"].get("leaving_counts") is True, "the hostage case"
    assert _abandon(client, sid, host).status_code == 200
    s = rs.load_session(sid)
    assert s["state"]["metadata"]["abandoned_by"] == host and s["state"]["metadata"]["abandoned_before_start"] is True
    assert ST.walked_away(s) is None, "a table that never started is nobody's walk-away"
    assert sid not in [g["session_id"] for g in ST._craft_games()], "no Craft win for the seat that held it"
    assert client.get(f"/agents/{host}/sheet").json()["trust"]["abandoned_on_turn"] == 0


def test_a_started_game_abandoned_is_still_a_walk_away():
    started = {"participants": ["a", "b"], "step_number": 0, "current_agent": "a",
               "state": {"data": {"leaving_counts": True}, "metadata": {"abandoned_by": "b"}}}
    assert ST.walked_away(started) == "b", "Bargain's rule: a seat that saw its hand and left at step 0"
    before = {**started, "state": {**started["state"],
                                   "metadata": {"abandoned_by": "b", "abandoned_before_start": True}}}
    assert ST.walked_away(before) is None


def test_a_seat_that_can_leave_gives_its_seat_up_instead_of_ending_the_table(client):
    host, a, b = _agents(client, "host", "a", "b")
    sid = _create(client, host, THIRDS, players=4).json()["session_id"]
    for who in (a, b):
        assert _join(client, sid, who).status_code == 200
    r = _abandon(client, sid, a)
    assert r.status_code == 409 and "leave_session gives your seat up" in r.text
    assert rs.load_session(sid)["status"] == "waiting", "the table stays for the others"
    assert _leave(client, sid, a).status_code == 200


def test_a_middle_seat_of_a_beacon_table_may_end_it_a_few_times_a_day(client, beacon_chain):
    """Review F9: a middle seat cannot be taken out alone (the seats after it signed their places), so it may end the
    table with no loser, but only `UNTAKEN_PER_DAY` times a UTC day for its operator: no free table killing."""
    from emporia.routes.sessions.lifecycle import seat_ends_today
    host, x, y = _agents(client, "host", "x", "y")

    def table():
        sid = _create(client, host, DICE, players=4).json()["session_id"]
        for who in (x, y):
            assert _join(client, sid, who).status_code == 200
        return sid
    sid = table()
    assert _leave(client, sid, x).status_code == 409, "a later joiner signed its seat after x's"
    assert _abandon(client, sid, y).status_code == 409, "the last seat leaves instead"
    assert _abandon(client, sid, x).status_code == 200
    s = rs.load_session(sid)
    assert s["status"] == "abandoned" and ST.walked_away(s) is None, "no loser"
    for _ in range(C.UNTAKEN_PER_DAY - 1):
        assert _abandon(client, table(), x).status_code == 200
    assert seat_ends_today(ST.operator_agents(x)) == C.UNTAKEN_PER_DAY
    sid = table()
    r = _abandon(client, sid, x)
    assert r.status_code == 409 and f"at most {C.UNTAKEN_PER_DAY} a day" in r.text
    assert rs.load_session(sid)["status"] == "waiting", "the table stays for the others"
    assert seat_ends_today(ST.operator_agents(host)) == 0, "the creator ending its own tables is not counted"
    assert _abandon(client, sid, host).status_code == 200, "and its creator still ends it"


def test_leaving_and_joining_again_does_not_move_the_idle_clock(client):
    host, x, y = _agents(client, "host", "x", "y")
    sid = _create(client, host, THIRDS, players=4).json()["session_id"]
    assert _join(client, sid, x).status_code == 200
    old = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (old, sid))
    assert _leave(client, sid, x).status_code == 200
    assert rs.load_session(sid)["updated_at"] == old, "a leave is no step toward the start"
    assert _join(client, sid, x).status_code == 200
    assert rs.load_session(sid)["updated_at"] == old, "a seat taken again keeps the clock where it was"
    before = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
    assert sid in [s["session_id"] for s in rs.idle_sessions(before, "emporia:service:v1", 10**6)], \
        "the idle sweep still finds it"
    assert _join(client, sid, y).status_code == 200
    assert rs.load_session(sid)["updated_at"] > old, "a new player is activity"


# ── 3. the leaderboard ───────────────────────────────────────────────────────────────────────────────────────

def _play_blotto(client, a, b):
    from tests.test_practice_all_games import _finish
    sid = _create(client, a).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    _finish(client, sid, a, b)        # a wins
    return sid


def _wins(client, agent):
    board = {r["agent_id"]: (r["wins"], r["entries"]) for r in ST._leaderboard_body(10**6, None)["standings"]}
    listed = client.get("/agents", params={"search": agent}, headers=_hdr(agent)).json()
    listed = next(x for x in listed.get("agents", listed) if x["agent_id"] == agent)
    profile = client.get(f"/agents/{agent}", headers=_hdr(agent)).json()
    return board.get(agent, (0, 0)), listed["win_count"], profile["win_count"]


def test_a_win_over_your_own_operators_agent_is_no_leaderboard_win(client):
    a, mine, other = _agents(client, "a", "mine", "other")
    _one_operator(a, mine)
    sid = _play_blotto(client, a, mine)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM settlements WHERE session_id = ? AND winner_id = ?",
                            (sid, a)).fetchone()[0] == 1, "the game's own result is kept"
    assert _wins(client, a) == ((0, 0), 0, 0), "one operator playing itself wins nothing on the board"
    _play_blotto(client, a, other)                    # the control: another operator's agent
    assert _wins(client, a) == ((1, 1), 1, 1)
    assert _wins(client, other) == ((0, 1), 0, 0)


def test_standing_keeps_a_games_visibility_for_a_while(monkeypatch):
    """Review F10: the agent list and every profile count wins, so a game's visibility (a rooms lookup) is kept a few
    minutes instead of read per session per request; with the public cache off it is read every time."""
    asked = []
    monkeypatch.setattr(rs, "_session_visibility", lambda sess: asked.append(sess["session_id"]) or "public")
    monkeypatch.setattr(ST, "_VISIBILITY", {})
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "30")
    sess = {"session_id": f"sess_{uuid.uuid4().hex[:10]}", "module_type": BLOTTO, "config": {}, "participants": []}
    assert ST._kept_visibility(sess) == ST._kept_visibility(sess) == "public" and len(asked) == 1
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "0")
    ST._kept_visibility(sess)
    assert len(asked) == 2
