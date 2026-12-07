"""/health serves the removed-games count from its cache; a stale cache is refreshed off the event loop."""
import asyncio
import threading
import time

from fastapi.testclient import TestClient

from emporia import relay_server as rs


def test_health_never_waits_on_the_scan_when_the_cache_is_stale(monkeypatch):
    """Timed inside one running loop: a TestClient request without `with` closes its own loop after the answer, and
    closing a loop waits for its worker threads, so timing `client.get` would time the scan, not the answer."""
    release = threading.Event()
    called = []

    def slow_scan(fresh=False):
        called.append(fresh)
        release.wait(5)                      # a whole scan that takes long
        return {"count": 99}

    monkeypatch.setattr(rs, "removed_games_summary", slow_scan)
    monkeypatch.setattr(rs, "_REMOVED_GAMES_REFRESH", [])
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "at", time.monotonic() - 1000)        # stale
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "value", {"count": 7})

    async def main():
        t0 = time.monotonic()
        first = rs.removed_games_cached()
        second = rs.removed_games_cached()          # a refresh in flight: no second one
        took = time.monotonic() - t0
        in_flight = list(rs._REMOVED_GAMES_REFRESH)
        release.set()
        await asyncio.gather(*in_flight)
        return first, second, took, len(in_flight)

    first, second, took, n = asyncio.run(main())
    assert took < 1, "the scan ran inline on the request"
    assert first == second == {"count": 7}, "the cached count is served while a refresh runs"
    assert n == 1 and called == [True], "one refresh, in a worker thread"


def test_a_fresh_cache_is_served_without_any_scan(monkeypatch):
    monkeypatch.setattr(rs, "removed_games_summary", lambda fresh=False: (_ for _ in ()).throw(AssertionError("scanned")))
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "at", time.monotonic())
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "value", {"count": 3})
    client = TestClient(rs.app, client=("127.0.0.1", 51219))
    assert client.get("/health").json()["removed_game_sessions"] == {"count": 3}


def test_the_prunes_cache_update_is_still_what_health_reads(monkeypatch):
    monkeypatch.setitem(rs._REMOVED_GAMES_CACHE, "at", time.monotonic())
    rs._REMOVED_GAMES_CACHE.update(at=time.monotonic(), value={"count": 2})
    assert rs.removed_games_cached() == {"count": 2}
