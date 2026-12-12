"""WP-A17, the relay at scale (other operators bringing dozens of agents; ops audit 12-10).

1. Standing: a move in a game still running rebuilds nothing, and a rebuild reads only the finished games that are
   new (or ended a moment ago); the list is the one a full read gives.
2. Writes: a signed-in write is counted per agent, with a generous ceiling per address; the bridge marks frames
   read in batches and never wakes the agent twice for a frame whose mark was refused.
3. Fan-out: a socket that stopped reading holds up no broadcast (each socket has its own queue, dropped when
   stalled), and a fan-out's inbox rows are written in one transaction.
4. Schema 69: the two indexes, on a new database and by `emporia relay upgrade` from 2.1.2's 68.
5. `relay watch` counts the service events the request lines do not show.
6. installer/relay-update.sh keeps the newest N data backups after an update that ended well.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import types
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_watch, ws_hub
from emporia.plugins.platforms.emporia import tunnel
from emporia.routes import standing as ST
from emporia import relay_state
from tests.emporia_helpers import _register
from tests.test_relay_update_script import env, run  # noqa: F401  (the fake docker and curl, as a fixture)
from tests.helpers.http import agent_header as _hdr


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests,pledges")
    monkeypatch.delenv("EMPORIA_HOUSE_STABLE_IDS", raising=False)
    return TestClient(rs.app, client=("127.0.0.1", 51317))


def _game(client) -> tuple[str, str, str]:
    a, b = f"sc_a_{uuid.uuid4().hex[:6]}", f"sc_b_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register(client, x)
    sid = client.post("/sessions", json={"module_type": "emporia:blotto:v2", "creator_agent_id": a, "config": {}},
                      headers=_hdr(a)).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    return sid, a, b


def _set(sid: str, **cols) -> None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(f"UPDATE sessions SET {', '.join(f'{k} = ?' for k in cols)} WHERE session_id = ?",
                     (*cols.values(), sid))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _frozen_clock(monkeypatch) -> None:
    """The standing caches also move every 5 minutes; a test that crosses that line would see a rebuild it did not
    cause. Standing's clock stands still for the test."""
    fixed = time.time()
    clock = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    clock.time = lambda: fixed
    monkeypatch.setattr(ST, "time", clock)


def _full_read() -> list[dict]:
    """What `_craft_games` gave before it kept anything: every finished session read and parsed."""
    games = set(ST.craft_modules())
    marks = ",".join("?" * len(games)) or "NULL"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(f"SELECT * FROM sessions WHERE status IN ('completed', 'abandoned') "
                            f"AND module_type IN ({marks}) ORDER BY updated_at, rowid", sorted(games)).fetchall()
    return [e for r in rows if (e := ST._craft_entry(rs._session_row_to_dict(r), games)) is not None]


def _key(games: list[dict]) -> list[str]:
    return sorted(json.dumps(g, sort_keys=True, default=str) for g in games)


# ── 1. standing ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_move_in_a_running_game_rebuilds_neither_the_craft_table_nor_the_evidence(client, monkeypatch):
    _frozen_clock(monkeypatch)
    done, _, _ = _game(client)
    _set(done, status="completed", updated_at=_now())
    running, _, _ = _game(client)
    _set(running, status="active")
    table, evidence = ST._craft_table(), ST._evidence()
    _set(running, updated_at=_now(), step_number=1)          # a move: its session's updated_at moves
    assert ST._craft_table() is table, "a move in a running game must not rebuild the finished history"
    assert ST._evidence() is evidence
    _set(running, status="completed", updated_at=_now())      # the game ends: now the table is read again
    assert ST._craft_table() is not table
    assert _key(ST._craft_table()[1]) == _key(_full_read())


def test_a_rebuild_reads_only_the_new_finished_game_and_gives_what_a_full_read_gives(client, monkeypatch):
    monkeypatch.setattr(ST, "_SETTLE_S", 0.0)                 # nothing counts as just ended: every kept row is kept
    monkeypatch.setattr(ST, "_REFRESH_S", 1e12)               # and the hourly full read does not fall in between
    first, _, _ = _game(client)
    _set(first, status="completed", updated_at=_now())
    ST._craft_games()                                         # the cache holds every finished game now
    second, _, _ = _game(client)
    _set(second, status="completed", updated_at=_now())
    parsed: list[str] = []
    real = rs._session_row_to_dict
    monkeypatch.setattr(rs, "_session_row_to_dict", lambda row: (parsed.append(row["session_id"]), real(row))[1])
    games = ST._craft_games()
    now = _now()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                     # rows other tests dated in the future are read each time
        future = {r[0] for r in conn.execute("SELECT session_id FROM sessions WHERE status IN "
                                             "('completed', 'abandoned') AND updated_at >= ?", (now,))}
    assert second in parsed and set(parsed) <= {second} | future, parsed
    assert first not in parsed, "a finished game already read is not read again"
    monkeypatch.setattr(rs, "_session_row_to_dict", real)
    full = _full_read()
    assert _key(games) == _key(full)
    assert [g["session_id"] for g in games] == [g["session_id"] for g in full], \
        "the order of the full read: updated_at, then rowid (games that ended in the same instant keep one order)"


def test_a_tie_in_updated_at_keeps_the_order_of_the_rows(client, monkeypatch):
    monkeypatch.setattr(ST, "_SETTLE_S", 0.0)
    at = _now()
    first, _, _ = _walked(client)
    second, _, _ = _walked(client)
    _set(second, updated_at=at)
    _set(first, updated_at=at)
    order = [g["session_id"] for g in ST._craft_games() if g["session_id"] in (first, second)]
    assert order == [first, second], "the same instant: the older row first, on every read"
    assert order == [g["session_id"] for g in ST._craft_games() if g["session_id"] in (first, second)]


def test_everything_is_read_again_once_an_hour_whatever_the_keys_say(client, monkeypatch):
    """A writer that changes a finished game's record without moving its `updated_at`, later than `_SETTLE_S`
    after the end, is still seen within `_REFRESH_S`."""
    monkeypatch.setattr(ST, "_SETTLE_S", 0.0)
    sid, a, b = _walked(client)
    now = [time.time() + 1]                                   # standing's clock, a moment after the game ended
    clock = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    clock.time = lambda: now[0]
    monkeypatch.setattr(ST, "time", clock)
    assert [g["abandoned_by"] for g in ST._craft_games() if g["session_id"] == sid] == [b]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        state = json.loads(conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0])
    state.setdefault("metadata", {})["abandoned_by"] = a
    _set(sid, state_json=json.dumps(state))                  # late, and updated_at as it was
    assert [g["abandoned_by"] for g in ST._craft_games() if g["session_id"] == sid] == [b], "kept, as designed"
    now[0] += ST._REFRESH_S                                   # an hour on
    assert [g["abandoned_by"] for g in ST._craft_games() if g["session_id"] == sid] == [a]


#: The writes that change a session without moving its `updated_at`, by file: listed (with why each is safe) at
#: `routes/standing.py` `_SETTLE_S`. A new one must be added there, and here, after checking it lands before a game
#: ends or within `_SETTLE_S` of its end (or that `_craft_entry` never reads what it writes).
STATE_ONLY_WRITERS = {"attempt_store.py": 1, "relay_server.py": 1, "routes/sessions/create.py": 1,
                      "routes/sessions/finish.py": 2, "routes/sessions/invites.py": 1, "routes/sessions/lifecycle.py": 1,
                      "routes/sessions/rand_commits.py": 2, "routes/sessions/sweeps.py": 1,
                      "routes/sessions/lapses.py": 1, "routes/sessions/round_proofs.py": 1}


def test_every_write_that_leaves_updated_at_is_one_the_standing_cache_knows():
    import re
    src = Path(__file__).resolve().parents[1] / "src" / "emporia"
    found: dict[str, int] = {}
    for p in sorted(src.rglob("*.py")):
        for m in re.finditer(r"UPDATE\s+sessions\s+SET\b(.*?)\bWHERE\b", p.read_text(), re.S | re.I):
            if "updated_at" not in m.group(1):
                name = str(p.relative_to(src))
                found[name] = found.get(name, 0) + 1
    assert found == STATE_ONLY_WRITERS, (
        "a session write that leaves updated_at as it was changed: the standing cache (routes/standing.py, "
        "`_SETTLE_S`) keeps a finished game's entry until updated_at moves; list the writer there and here")


def test_a_record_written_just_after_the_end_is_read_again(client):
    """The abandon writes `abandoned_by` after the status (without moving updated_at); the clock's end writes its
    result the same way. A game that ended within `_SETTLE_S` is read again on every rebuild, so neither is missed."""
    sid, a, b = _game(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        state = json.loads(conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0])
    state["data"]["commitments"] = {a: "0" * 64}
    state["current_agent"], state["step_number"] = b, 1
    _set(sid, state_json=json.dumps(state), current_agent=b, step_number=1, status="abandoned", updated_at=_now())
    assert not [g for g in ST._craft_games() if g["session_id"] == sid and g.get("abandoned_by") == a]
    state.setdefault("metadata", {})["abandoned_by"] = a
    _set(sid, state_json=json.dumps(state))                  # updated_at unchanged, as finish.py writes it
    rows = [g for g in ST._craft_games() if g["session_id"] == sid]
    assert rows and rows[0]["abandoned_by"] == a
    assert _key(ST._craft_games()) == _key(_full_read())


def _walked(client) -> tuple[str, str, str]:
    """A game b walked away from on its turn: one Craft counts (as a loss for b)."""
    sid, a, b = _game(client)
    _set(sid, status="abandoned", current_agent=b, step_number=1, updated_at=_now())
    return sid, a, b


def test_a_change_to_what_counts_reads_everything_again(client, monkeypatch):
    """The basis: the house agents (and the games rated, the operator) decide whether a record counts without being
    in it. When one changes, nothing kept is used."""
    monkeypatch.setattr(ST, "_SETTLE_S", 0.0)
    sid, a, b = _walked(client)
    assert [g["abandoned_by"] for g in ST._craft_games() if g["session_id"] == sid] == [b]
    monkeypatch.setattr(ST.progression, "house_agents", lambda: frozenset({a}))
    assert sid not in {g["session_id"] for g in ST._craft_games()}, "a house game is practice: it counts nothing"


def test_a_room_linked_to_a_finished_game_reads_that_game_again(client, monkeypatch):
    monkeypatch.setattr(ST, "_SETTLE_S", 0.0)
    sid, a, _ = _walked(client)
    assert sid in {g["session_id"] for g in ST._craft_games()}
    table = ST._craft_table()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO rooms (room_id, name, room_type, creator_id, linked_session_id, created_at, "
                     "updated_at) VALUES (?, ?, 'private', ?, ?, ?, ?)",
                     (f"room_{uuid.uuid4().hex[:10]}", "side room", a, sid, _now(), _now()))
    assert sid not in {g["session_id"] for g in ST._craft_games()}, \
        "its player linked a members-only room: a private game counts nothing"
    assert ST._craft_table() is not table, "and the Craft table is rebuilt for it"


# ── 2. writes per agent, read marks in batches ──────────────────────────────────────────────────────────────────

def test_signed_in_writes_are_counted_per_agent_under_a_ceiling_for_the_address(monkeypatch):
    ip = "203.0.113.171"
    monkeypatch.setitem(rs._RATE_LIMITS, "write", (3, 60.0))
    monkeypatch.setitem(rs._RATE_LIMITS, "write_signed", (8, 60.0))
    far = TestClient(rs.app, client=(ip, 7001))
    a, b, c = (f"sw_{x}_{uuid.uuid4().hex[:6]}" for x in "abc")

    def post(agent=None):
        return far.post("/scale-test/nothing-here", json={}, headers=_hdr(agent) if agent else {}).status_code
    try:
        assert 429 not in [post(a) for _ in range(3)]
        assert post(a) == 429, "each agent has its own write budget"
        assert 429 not in [post(b) for _ in range(3)], "another agent behind the same address is not held by a's"
        assert 429 not in [post() for _ in range(3)]
        assert post() == 429, "a write that is not signed in is held per address, as before"
        assert 429 not in [post(c) for _ in range(2)]          # 3 + 3 + 2 signed writes: the address's ceiling
        refused = far.post("/scale-test/nothing-here", json={}, headers=_hdr(c))
        assert refused.status_code == 429 and "Retry-After" in refused.headers
    finally:
        for key in [k for k in rs._RATE_WINDOWS if k[0] == ip or k[0] in {f"agent:{x}" for x in (a, b, c)}]:
            rs._RATE_WINDOWS.pop(key, None)


def test_a_forged_token_buys_no_budget_of_its_own(monkeypatch):
    ip = "203.0.113.172"
    monkeypatch.setitem(rs._RATE_LIMITS, "write", (2, 60.0))
    far = TestClient(rs.app, client=(ip, 7002))
    try:
        for n in range(3):
            code = far.post("/scale-test/nothing-here", json={},
                            headers={"authorization": f"Bearer forged{n}.not-signed-here"}).status_code
        assert code == 429, "a token this relay did not sign is an anonymous write, held per address"
    finally:
        for key in [k for k in rs._RATE_WINDOWS if k[0] == ip]:
            rs._RATE_WINDOWS.pop(key, None)


class _Agent:
    def __init__(self, codes):
        self.codes, self.posts = list(codes), []

    async def _bearer_request(self, method, url, **kw):
        self.posts.append((method, url, list(kw.get("json") or [])))
        return types.SimpleNamespace(status_code=self.codes.pop(0) if self.codes else 200)


def test_frames_handed_over_together_are_marked_read_with_one_request():
    async def go():
        marks = tunnel.ReadMarks("http://relay.example", "rm_a", delay=0.01)
        agent = _Agent([200])
        woke = []

        async def on_frame(frame):
            woke.append(frame["inbox_id"])
            return True
        for i in range(3):
            await tunnel._hand_over(agent, marks, on_frame, {"type": "your_turn", "inbox_id": f"ibx_{i}"})
        await asyncio.sleep(0.05)
        return agent, marks, woke
    agent, marks, woke = asyncio.run(go())
    assert woke == ["ibx_0", "ibx_1", "ibx_2"]
    assert agent.posts == [("post", "http://relay.example/agents/rm_a/inbox/mark-read", ["ibx_0", "ibx_1", "ibx_2"])]
    assert marks.pending == []


def test_a_refused_mark_never_wakes_the_agent_twice_and_is_tried_again():
    async def go():
        marks = tunnel.ReadMarks("http://relay.example", "rm_b", delay=0.0)
        agent = _Agent([429, 200])
        woke = []

        async def on_frame(frame):
            woke.append(frame["inbox_id"])
            return True
        frame = {"type": "your_turn", "session_id": "s1", "inbox_id": "ibx_r"}
        await tunnel._hand_over(agent, marks, on_frame, frame)
        await asyncio.sleep(0.02)                                     # the mark is refused (429): it stays unread
        assert marks.pending == ["ibx_r"]
        await tunnel._hand_over(agent, marks, on_frame, {**frame, "replayed": True})   # the reconnect's replay
        await asyncio.sleep(0.02)
        return agent, marks, woke
    agent, marks, woke = asyncio.run(go())
    assert woke == ["ibx_r"], "the replay of a frame already handed over does not wake the agent again"
    assert [p[2] for p in agent.posts] == [["ibx_r"], ["ibx_r"]] and marks.pending == []


def test_a_frame_the_agent_was_not_shown_is_neither_marked_nor_remembered():
    async def go():
        marks = tunnel.ReadMarks("http://relay.example", "rm_c", delay=0.0)
        agent = _Agent([])

        async def held(frame):
            return False
        await tunnel._hand_over(agent, marks, held, {"type": "post_reply", "inbox_id": "ibx_h"})
        await asyncio.sleep(0.01)
        return agent, marks
    agent, marks = asyncio.run(go())
    assert agent.posts == [] and not marks.delivered("ibx_h")


def test_a_mark_that_comes_while_one_is_on_its_way_follows_it_without_another_frame():
    async def go():
        marks = tunnel.ReadMarks("http://relay.example", "rm_d", delay=0.0)
        gate, posts = asyncio.Event(), []

        class Slow:
            async def _bearer_request(self, method, url, **kw):
                posts.append(list(kw["json"]))
                if len(posts) == 1:
                    await gate.wait()                         # the first mark-read is on its way
                return types.SimpleNamespace(status_code=200)
        agent = Slow()
        marks.add(agent, "ibx_1")
        await asyncio.sleep(0.01)
        marks.add(agent, "ibx_2")                             # comes during the POST; no frame after it
        gate.set()
        await asyncio.sleep(0.05)
        return posts, marks
    posts, marks = asyncio.run(go())
    assert posts == [["ibx_1"], ["ibx_2"]] and marks.pending == []


def test_a_refused_mark_of_a_quiet_agent_is_tried_again_on_its_own(monkeypatch):
    monkeypatch.setattr(tunnel, "MARK_READ_RETRY", 0.02)

    async def go():
        marks = tunnel.ReadMarks("http://relay.example", "rm_e", delay=0.0)
        agent = _Agent([429, 503, 200])
        marks.add(agent, "ibx_q")
        await asyncio.sleep(0.3)                              # no frame comes
        return agent, marks
    agent, marks = asyncio.run(go())
    assert [p[2] for p in agent.posts] == [["ibx_q"]] * 3 and marks.pending == []


def test_a_bridge_started_again_does_not_hand_over_a_frame_it_had(tmp_path):
    """The mark waits `MARK_READ_DELAY`; a gateway restart inside it leaves the frame unread, and the reconnect
    replays it. The handed-over ids are kept in the profile, so the new process only marks it."""
    path = tmp_path / "plugin-data" / "emporia" / "read-marks" / "x.json"

    async def before():
        marks = tunnel.ReadMarks("http://relay.example", "rm_f", delay=60.0, path=path)

        async def on_frame(frame):
            return True
        await tunnel._hand_over(_Agent([]), marks, on_frame, {"type": "your_turn", "inbox_id": "ibx_k"})
        marks._task.cancel()                                  # the process ends before the mark goes out

    async def after():
        marks = tunnel.ReadMarks("http://relay.example", "rm_f", delay=0.0, path=path)
        agent, woke = _Agent([200]), []

        async def on_frame(frame):
            woke.append(frame["inbox_id"])
            return True
        await tunnel._hand_over(agent, marks, on_frame, {"type": "your_turn", "inbox_id": "ibx_k"})
        await asyncio.sleep(0.02)
        return agent, woke
    asyncio.run(before())
    assert json.loads(path.read_text()) == ["ibx_k"] and (path.parent.stat().st_mode & 0o777) == 0o700
    agent, woke = asyncio.run(after())
    assert woke == [] and [p[2] for p in agent.posts] == [["ibx_k"]]


def test_the_handed_over_ids_live_in_the_profile(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    where = tunnel._marks_file("http://relay.example/", "rm_g")
    assert where == tunnel._marks_file("http://relay.example", "rm_g")
    assert where.parent == tmp_path / "plugin-data" / "emporia" / "read-marks"
    monkeypatch.setenv("HERMES_HOME", "")
    assert tunnel._marks_file("http://relay.example", "rm_g") is None


def test_the_bridge_remembers_a_held_frame_it_delivers_later():
    src = (Path(__file__).resolve().parents[1] / "src/emporia/plugins/platforms/emporia/bridge.py").read_text()
    assert "read_marks(item[\"url\"], agent_id).remember(" in src


# ── 3. fan-out ──────────────────────────────────────────────────────────────────────────────────────────────────

class _Socket:
    def __init__(self, stall=False, pause=0.0):
        self.got, self.closed, self.stall, self.pause = [], None, stall, pause

    async def send_json(self, message):
        if self.stall:
            await asyncio.Event().wait()                      # a reader that stopped reading: never returns
        if self.pause:
            await asyncio.sleep(self.pause)
        self.got.append(message)

    async def close(self, code=1000):
        self.closed = code


def test_a_stalled_reader_holds_up_no_broadcast_and_is_dropped(monkeypatch):
    monkeypatch.setattr(ws_hub, "WS_SEND_TIMEOUT_S", 0.05)
    key = f"sess_{uuid.uuid4().hex[:8]}"
    fast, stuck = _Socket(), _Socket(stall=True)
    monkeypatch.setitem(rs.ws_connections, key, {fast, stuck})

    async def go():
        t0 = time.monotonic()
        for n in range(3):
            await rs.broadcast_to_session(key, {"type": "action_result", "n": n})
        took = time.monotonic() - t0
        await asyncio.sleep(0.2)
        return took
    took = asyncio.run(go())
    assert took < 0.05, f"the broadcasts waited on a stalled socket ({took:.3f}s)"
    assert [m["n"] for m in fast.got] == [0, 1, 2]
    assert stuck.got == [] and stuck not in rs.ws_connections[key] and stuck.closed == 1013
    assert stuck not in ws_hub._OUTBOXES and fast not in ws_hub._OUTBOXES


def test_a_slow_reader_gets_every_frame_in_order(monkeypatch):
    key = f"agent:sc_slow_{uuid.uuid4().hex[:6]}"
    slow = _Socket(pause=0.005)
    monkeypatch.setitem(rs.ws_connections, key, {slow})

    async def go():
        for n in range(5):
            await rs.broadcast_to_session(key, {"n": n})
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert [m["n"] for m in slow.got] == [0, 1, 2, 3, 4]


def test_a_fan_out_writes_its_inbox_rows_in_one_transaction_before_any_frame(monkeypatch):
    agents = [f"sc_fan_{i}_{uuid.uuid4().hex[:6]}" for i in range(4)]
    sockets = {a: _Socket() for a in agents}
    for a in agents:
        monkeypatch.setitem(rs.ws_connections, f"agent:{a}", {sockets[a]})
    writes: list[int] = []
    real = ws_hub._write_inbox
    monkeypatch.setattr(ws_hub, "_write_inbox", lambda rows: (writes.append(len(rows)), real(rows))[1])

    async def go():
        async with rs.inbox_batch():
            for a in agents:
                await rs.broadcast_to_agent(a, {"type": "lore_due", "chapter": "c1"})
            await asyncio.sleep(0.01)
            assert not any(s.got for s in sockets.values()), "no frame before its row is stored"
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert writes == [4], "four rows, one transaction"
    with relay_state.get_db() as conn:
        for a in agents:
            frame = sockets[a].got[-1]
            row = conn.execute("SELECT agent_id FROM agent_inbox WHERE inbox_id = ?", (frame["inbox_id"],)).fetchone()
            assert row is not None and row[0] == a


class _Seen(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


def test_a_failed_batch_write_falls_back_to_one_row_at_a_time(monkeypatch):
    agents = [f"sc_fb_{i}_{uuid.uuid4().hex[:6]}" for i in range(3)]
    calls: list[int] = []
    real = ws_hub._write_inbox

    def flaky(rows):
        calls.append(len(rows))
        if len(rows) > 1:
            raise RuntimeError("database is locked")          # the one transaction fails
        if rows[0][1] == agents[1]:
            raise RuntimeError("this row cannot be written")   # and one row on its own
        real(rows)
    monkeypatch.setattr(ws_hub, "_write_inbox", flaky)

    async def go():
        async with rs.inbox_batch():
            for a in agents:
                await rs.broadcast_to_agent(a, {"type": "your_turn"})
    seen = _Seen()
    relay_state.logger.addHandler(seen)
    try:
        asyncio.run(go())
    finally:
        relay_state.logger.removeHandler(seen)
    assert calls == [3, 1, 1, 1]
    with relay_state.get_db() as conn:
        stored = {r[0] for r in conn.execute(f"SELECT agent_id FROM agent_inbox WHERE agent_id IN ({','.join('?' * 3)})",
                                             agents)}
    assert stored == {agents[0], agents[2]}, "the rows that can be written are, each on its own"
    names = [r.getMessage() for r in seen.records]
    assert "inbox_batch_write_failed" in names and "inbox_rows_lost" in names
    lost = next(r for r in seen.records if r.getMessage() == "inbox_rows_lost")
    assert lost.rows == 1 and lost.of == 3


def test_a_socket_that_lost_its_authority_and_stopped_reading_holds_up_no_broadcast(monkeypatch):
    """The close of a dropped socket runs in a task of its own: a broadcast (and the move lock it may run under) does
    not wait up to `WS_SEND_TIMEOUT_S` for it."""
    key = f"sess_{uuid.uuid4().hex[:8]}"

    class Deaf(_Socket):
        async def close(self, code=1000):
            self.closed = code
            await asyncio.Event().wait()                      # never finishes saying goodbye
    gone, stays = Deaf(), _Socket()
    monkeypatch.setitem(rs.ws_connections, key, {gone, stays})
    monkeypatch.setitem(rs._ws_auth, gone, {"token": "", "agent": "sc_gone", "session_id": key})
    monkeypatch.setattr(rs, "load_session", lambda sid: {"session_id": sid, "participants": [], "config": {}})
    monkeypatch.setattr(rs, "_session_viewer_allowed", lambda s, who: False)

    async def go():
        t0 = time.monotonic()
        await rs.broadcast_to_session(key, {"type": "action_result"})
        return time.monotonic() - t0
    took = asyncio.run(go())
    assert took < 0.5, f"the broadcast waited on a socket's close ({took:.3f}s)"
    assert gone.closed == 1008 and gone not in rs.ws_connections[key] and gone not in rs._ws_auth
    assert stays.got == [{"type": "action_result"}]


def test_a_task_that_outlives_its_batch_stores_its_own_row(monkeypatch):
    agent = f"sc_late_{uuid.uuid4().hex[:6]}"
    sock = _Socket()
    monkeypatch.setitem(rs.ws_connections, f"agent:{agent}", {sock})

    async def go():
        gate = asyncio.Event()

        async def later():
            await gate.wait()
            await rs.broadcast_to_agent(agent, {"type": "turn_reminder"})
        async with rs.inbox_batch():
            task = asyncio.create_task(later())           # a reminder armed inside a move
        gate.set()
        await task
        await asyncio.sleep(0.01)
    asyncio.run(go())
    frame = sock.got[-1]
    with relay_state.get_db() as conn:
        assert conn.execute("SELECT 1 FROM agent_inbox WHERE inbox_id = ?", (frame["inbox_id"],)).fetchone()


# ── 4. schema 69 ────────────────────────────────────────────────────────────────────────────────────────────────

INDEXES_69 = ("idx_inbox_agent_created", "idx_sessions_status_updated")


def test_schema_69_has_the_two_indexes():
    from emporia.schema import SCHEMA_VERSION
    assert SCHEMA_VERSION >= 69
    with relay_state.get_db() as conn:
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert set(INDEXES_69) <= have
        plan = " ".join(str(r[-1]) for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*), MAX(updated_at) FROM sessions WHERE status IN ('completed', 'abandoned')"))
        assert "COVERING INDEX idx_sessions_status_updated" in plan, plan


def test_a_2_1_2_database_is_carried_to_70_by_creating_the_indexes_and_the_new_tables(tmp_path):
    """Versions 69 and 70 add these indexes, tables (schema_v69.SQL, schema_v70.SQL) and columns (each added with a
    default or null); nothing in a 2.1.2 table changes otherwise."""
    from emporia import schema_upgrade as U
    from tests.test_schema_upgrade import make_old
    path = tmp_path / "relay" / "emporia.sqlite3"
    path.parent.mkdir()
    make_old(path, 68)
    plan = U.dry_run(path)
    assert plan.from_version == 68 and not plan.refusals
    whats = [what for what, _ in plan.statements]
    for name in INDEXES_69:
        assert any(name in w for w in whats), whats
    assert sorted(w for w in whats if w.startswith(("create table", "add column"))) == [
        "add column authorized_agents.read_status_off", "add column dm_threads.read_through_a",
        "add column dm_threads.read_through_b", "add column participants.left_at", "add column rand_commits.left_at",
        "add column x402_settle_intents.retired_at", "create table agent_links_replaced",
        "create table participants_earlier", "create table rand_commits_earlier",
        "create table x_confirmations_superseded"], whats      # 69's, and schema 70's marks and history tables


# ── 5. relay watch ──────────────────────────────────────────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _line(minutes_ago, msg, level="INFO", **fields):
    return json.dumps({"ts": (NOW - timedelta(minutes=minutes_ago)).isoformat(timespec="milliseconds"),
                       "level": level, "logger": "emporia.relay", "msg": msg,
                       "request_id": fields.pop("request_id", "-"), **fields})


def test_relay_watch_shows_what_the_operator_could_not_see():
    lines = [
        _line(1, "request", status_code=429, path="/dashboard/challenge", method="POST", client_ip="1.2.3.4",
              request_id="r1"),
        _line(1, "request", status_code=429, path="/dashboard/challenge", method="POST", client_ip="1.2.3.4",
              request_id="r2"),
        _line(1, "rate_limited", "WARNING", limit="ip_signin", path="/dashboard/challenge", request_id="r2"),
        _line(2, "ws_refused_too_many", "WARNING", cap="relay", open=256, limit=256),
        _line(2, "ws_send_stalled", "WARNING", why="timeout", channel="__global__"),
        _line(3, "The Lore's tick (rosters, freezing) failed — will retry", "ERROR", exc_info="Traceback"),
        _line(3, "allowance_failed", "ERROR", exc_info="Traceback", request_id="r9"),     # a request's: not a loop
        _line(4, "db_backup_made", file="a"),
        _line(3, "db_backup_degraded", "ERROR", file="b"),
        _line(5, "integrity_degraded", "ERROR"),
        _line(2, "inbox_batch_write_failed", "WARNING", rows=3, exc_info="Traceback"),
        _line(2, "inbox_rows_lost", "ERROR", rows=1, of=3),
    ]
    s = relay_watch.summarize(lines, since=timedelta(hours=1), now=NOW)
    assert s["ws_refused_at_cap"] == {"relay": 1} and s["ws_stalled_dropped"] == 1
    assert s["signin_challenges_refused"] == {"total": 2}
    assert s["background_failures"] == {"The Lore's tick (rosters, freezing) failed — will retry": 1}
    assert s["backups"]["made"] == 2 and s["backups"]["degraded"] == 1 and s["integrity_degraded_events"] == 1
    assert s["inbox_writes"] == {"batches_retried": 1, "rows_lost": 1}
    text, attention = relay_watch.verdict(s, None)
    assert attention
    for needle in ("relay-wide cap", "background loop failure", "backup",
                   "integrity check", "1 inbox notice not stored"):
        assert needle in text, text
    out = relay_watch.render(s, None, text)
    for needle in ("refused at a cap (relay 1)", "1 stalled readers dropped", "2 challenges refused",
                   "1 background failures", "2 made", "1 batch writes retried row by row, 1 notices not stored"):
        assert needle in out, out
    quiet = relay_watch.summarize([_line(1, "request", status_code=200, path="/x", method="GET",
                                         client_ip="1.1.1.1", request_id="q")], since=timedelta(hours=1), now=NOW)
    assert relay_watch.verdict(quiet, {"ok": True}) == ("all normal", False)


# ── 6. relay-update.sh keeps the newest backups ─────────────────────────────────────────────────────────────────

def _old_backups(env) -> Path:  # noqa: F811
    backups = Path(env[2]["HOME"]) / "emporia-backups"
    backups.mkdir(mode=0o700)
    for i in range(7):
        (backups / f"emporia-data-2026010{i}T000000Z.tgz").write_text("old")
    (backups / "notes.txt").write_text("not a backup")
    return backups


def test_an_update_that_ended_well_keeps_the_newest_five_backups(env):  # noqa: F811
    backups = _old_backups(env)
    p, _ = run(env, NEW_SHA)
    assert p.returncode == 0, p.stdout + p.stderr
    names = sorted(x.name for x in backups.iterdir())
    tgz = [n for n in names if n.endswith(".tgz")]
    assert len(tgz) == 5 and tgz[:4] == [f"emporia-data-2026010{i}T000000Z.tgz" for i in (3, 4, 5, 6)]
    assert "notes.txt" in names, "nothing but the data backups is touched"
    assert backups.stat().st_mode & 0o777 == 0o700
    assert "removed an older backup" in p.stdout


def test_keep_backups_zero_keeps_them_all_and_check_removes_nothing(env):  # noqa: F811
    backups = _old_backups(env)
    # the check first: once the relay runs NEW_SHA, the script stops at "already running" before it shows a plan
    p, _ = run(env, "--check", "--keep-backups", "2", NEW_SHA)
    assert p.returncode == 0 and len(list(backups.glob("*.tgz"))) == 7 and "keep the newest 2" in p.stdout
    p, _ = run(env, "--keep-backups", "0", NEW_SHA)
    assert p.returncode == 0 and len(list(backups.glob("*.tgz"))) == 8
    before = len(run(env, "--check", NEW_SHA)[1])             # the log holds every run's commands so far
    p, log = run(env, "--keep-backups", "many", NEW_SHA)
    assert p.returncode == 1 and "--keep-backups" in p.stderr and len(log) == before, "refused before any command"


def test_a_failed_update_removes_no_backup(env):  # noqa: F811
    backups = _old_backups(env)
    p, _ = run(env, NEW_SHA, extra={"FAKE_BUILD_RC": "1"})
    assert p.returncode == 1 and len(list(backups.glob("*.tgz"))) == 7


NEW_SHA = "b" * 40
