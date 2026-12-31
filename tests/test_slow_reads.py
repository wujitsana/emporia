"""Reads a page makes once per game or per round: one connection, one query."""
import sqlite3
import threading

from emporia import rooms
from emporia.routes import beacon as beacon_route
from emporia.routes import lore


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
