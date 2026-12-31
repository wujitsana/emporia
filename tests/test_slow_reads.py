"""Reads a page makes once per game or per round: one connection, one query. And what a first page asks for does not
hold up the event loop, so `/health` answers beside it."""
import asyncio
import inspect
import sqlite3
import threading
import time

from fastapi.testclient import TestClient

from emporia import public_records, relay_state, rooms
from emporia import relay_server as rs
from emporia.routes import agents as agents_route
from emporia.routes import beacon as beacon_route
from emporia.routes import lore
from emporia.routes import standing, whats_next


def _rooms_file(path, *linked):
    with sqlite3.connect(path) as conn:
        rooms.init_rooms_schema(conn)
    conn.close()
    for sid in linked:
        rooms.create_room(name=f"for {sid}", creator_id="alpha", linked_session_id=sid, db_path=path)


def test_a_games_rooms_are_read_over_one_connection_and_always_fresh(tmp_path, monkeypatch):
    path = tmp_path / "rooms.db"
    _rooms_file(path, "sess_a")
    opened, connect = [], rooms._connect
    assert len(rooms.get_rooms_for_session("sess_a", path)) == 1
    monkeypatch.setattr(rooms, "_connect", lambda p=None: opened.append(p) or connect(p))
    for i in range(20):
        assert rooms.get_rooms_for_session(f"sess_{i}", path) == []
    assert not opened
    rooms.create_room(name="later", creator_id="beta", linked_session_id="sess_7", db_path=path)      # its own connection
    assert [r.creator_id for r in rooms.get_rooms_for_session("sess_7", path)] == ["beta"]
    # another file put in its place (a restored copy) is read, not the old one
    other = tmp_path / "other.db"
    _rooms_file(other, "sess_z")
    for tail in ("-wal", "-shm"):
        (tmp_path / f"rooms.db{tail}").unlink(missing_ok=True)
    with sqlite3.connect(other) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    other.replace(path)
    assert len(rooms.get_rooms_for_session("sess_z", path)) == 1 and rooms.get_rooms_for_session("sess_a", path) == []


def test_each_thread_reads_over_its_own_connection(tmp_path):
    path, got = tmp_path / "rooms.db", []
    _rooms_file(path, "sess_a")
    workers = [threading.Thread(target=lambda: got.append(len(rooms.get_rooms_for_session("sess_a", path)))) for _ in range(4)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert got == [1, 1, 1, 1]


def test_stored_rounds_are_read_at_once_and_only_the_others_are_asked_for(fresh_relay_db, monkeypatch):
    from emporia import relay_state
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.executemany("INSERT INTO beacon_rounds (round, signature, fetched_at) VALUES (?, ?, '')",
                         [(r, f"sig{r}") for r in range(1000, 1400)])
    asked = []
    monkeypatch.setattr(beacon_route, "signature", lambda r: asked.append(r) or None)
    monkeypatch.setattr(lore, "_BEACONS", {})
    monkeypatch.setattr(lore, "_INFLIGHT", {1000, 1399, 1400})
    lore._fetch_rounds([1000, 1399, 1400])
    assert lore._BEACONS == {1000: "sig1000", 1399: "sig1399"} and asked == [1400] and not lore._INFLIGHT


def test_health_answers_while_another_thread_holds_the_database_lock(fresh_relay_db, monkeypatch):
    monkeypatch.setattr(public_records, "_COUNT", {})
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "at", time.monotonic())     # no refresh of its own meanwhile
    held, answered, told = threading.Event(), threading.Event(), []

    def hold():
        with relay_state.DB_LOCK:
            held.set()
            told.append(answered.wait(10))

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    body = TestClient(rs.app).get("/health").json()
    answered.set()
    holder.join()
    assert told == [True] and body["session_count"] == 0 and body["schema_version"] == rs.SCHEMA_VERSION


def test_health_counts_the_games_off_the_event_loop(fresh_relay_db, monkeypatch):
    on_loop = []

    def count(statuses=None):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return 0

    monkeypatch.setattr(public_records, "public_session_count", count)
    assert TestClient(rs.app).get("/health").status_code == 200 and on_loop == [False]


def test_what_a_first_page_asks_for_runs_in_a_worker_thread():
    """A plain `def` route runs in a worker thread; an `async def` one that computes standing stops every request."""
    for route in (standing.relay_summary, agents_route.list_agents, whats_next.whats_next_facts, rs.ui_config):
        assert not inspect.iscoroutinefunction(route), route.__name__


def test_threads_that_ask_for_the_table_together_build_it_once(fresh_relay_db, monkeypatch):
    built = []

    def slow_games():
        built.append(1)
        time.sleep(0.2)
        return []

    monkeypatch.setattr(standing, "craft_games", slow_games)
    monkeypatch.setattr(standing, "_TABLE_CACHE", {"key": None, "value": None, "calls": None})
    workers = [threading.Thread(target=standing.craft_table) for _ in range(4)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert built == [1]


def test_a_holder_of_the_database_lock_does_not_wait_for_another_threads_table(fresh_relay_db, monkeypatch):
    monkeypatch.setattr(standing, "_TABLE_CACHE", {"key": None, "value": None, "calls": None})
    assert standing._TABLE_BUILD.acquire(timeout=5)     # another thread's rebuild, which needs the lock held below
    try:
        with relay_state.DB_LOCK:
            assert standing.craft_table()[1] == []
    finally:
        standing._TABLE_BUILD.release()
