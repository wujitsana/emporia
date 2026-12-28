"""`records`: a filter is applied, echoed or refused, never silently dropped (2.1.2 late fix)."""
# beacon-rules: names a beacon game as text only (the Tesseract module id is a records filter value; the games played here are blotto)
import pytest
from fastapi.testclient import TestClient

from emporia import mcp_server
from emporia.relay_server import app
from tests.test_agreed import _finished_with


@pytest.fixture
def client(monkeypatch):
    c = TestClient(app, client=("127.0.0.1", 51219))
    monkeypatch.setattr(mcp_server, "_bearer_request",
                        lambda method, url, **kw: c.get("/" + url.split("/", 3)[3], params=kw.get("params")))
    return c


def test_one_finished_game_returns_exactly_that_game(client):
    first, _, _ = _finished_with(client, {})
    second, _, _ = _finished_with(client, {})       # two finished games on the relay: the other must not appear
    out = mcp_server.records(kind="results", session_id=first)
    assert [x["session_id"] for x in out["results"]] == [first]
    assert second not in str(out["results"])
    assert out["filters"] == {"session_id": first}


def test_the_relay_filters_by_session_itself(client):
    sid, _, _ = _finished_with(client, {})
    _finished_with(client, {})
    got = client.get("/results", params={"session_id": sid}).json()
    assert [x["session_id"] for x in got["results"]] == [sid] and got["session_id"] == sid


def test_an_older_relay_that_ignores_the_filter_still_gives_one_game(client, monkeypatch):
    sid, _, _ = _finished_with(client, {})
    other, _, _ = _finished_with(client, {})
    monkeypatch.setattr(mcp_server, "_bearer_request",
                        lambda method, url, **kw: client.get("/" + url.split("/", 3)[3],
                                                             params={k: v for k, v in (kw.get("params") or {}).items()
                                                                     if k != "session_id"}))
    out = mcp_server.records(kind="results", session_id=other)
    assert [x["session_id"] for x in out["results"]] == [other] and sid not in str(out["results"])


def test_games_another_test_file_dated_ahead_do_not_hide_a_new_one(client):
    from emporia import relay_state
    from conftest import games_dated_ahead_back_to_now
    ahead, _, _ = _finished_with(client, {})
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET updated_at = '2999-01-01T00:00:00+00:00' WHERE session_id = ?", (ahead,))
    _finished_with(client, {})
    newest = lambda: client.get("/results", params={"limit": 1}).json()["results"][0]["session_id"]
    assert newest() == ahead
    assert games_dated_ahead_back_to_now() >= 1
    new, _, _ = _finished_with(client, {})
    assert newest() == new


def test_a_bogus_id_is_the_relays_refusal_never_another_game(client):
    _finished_with(client, {})
    out = mcp_server.records(kind="results", session_id="sess_does_not_exist")
    assert "error" in out and not out.get("results")


def test_a_game_not_finished_says_so(client):
    import uuid
    from tests.emporia_helpers import _register_keyed
    a = f"rf_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:blotto:v2", "creator_agent_id": a, "config": {}},
                      headers={"x-emporia-agent-id": a}).json()["session_id"]
    out = mcp_server.records(kind="results", session_id=sid)
    assert out["finished"] is False and out["results"] == [] and "not finished" in out["message"]


def test_a_filter_the_kind_does_not_read_is_refused(client):
    for kind, kw in (("results", {"since": "2026-01-01"}), ("settlements", {"module_type": "x"}),
                     ("export", {"session_id": "sess_x"}), ("counterparty", {"agent_id": "a", "limit": 3}),
                     ("models", {"agent_id": "a"})):
        out = mcp_server.records(kind=kind, **kw)
        assert out["success"] is False and "does not read" in out["error"], (kind, out)


def test_every_answer_echoes_the_filters_that_ran(client):
    out = mcp_server.records(kind="results", module_type="emporia:blotto:v2", limit=3)
    assert out["filters"] == {"module_type": "emporia:blotto:v2", "limit": 3}
    assert mcp_server.records(kind="results")["filters"] == {"limit": 10}


def test_with_a_session_id_the_list_filters_are_refused_not_echoed(client):
    out = mcp_server.records(kind="results", session_id="sess_x", limit=5, module_type="emporia:blotto:v2")
    assert out["success"] is False and "call again without module_type, limit" in out["error"]
    assert "it reads" not in out["error"], "no list of filters that includes the ones just refused"


def test_an_older_relay_without_the_game_among_its_newest_says_so(client, monkeypatch):
    """A 2.1.1 relay ignores session_id and lists its newest results; a game not among them is said, not an empty
    answer that reads as 'no result'."""
    sid, _, _ = _finished_with(client, {})

    def old_relay(method, url, **kw):
        if url.endswith("/results"):
            return type("R", (), {"status_code": 200, "text": "", "json": lambda self: {"results": []}})()
        return client.get("/" + url.split("/", 3)[3], params=kw.get("params"))
    monkeypatch.setattr(mcp_server, "_bearer_request", old_relay)
    out = mcp_server.records(kind="results", session_id=sid)
    assert out["results"] == [] and "newest results only" in out["message"] and sid in out["message"]


def test_practice_reads_the_practice_tables_and_an_older_relay_says_it_cannot(client, monkeypatch):
    out = mcp_server.records(kind="practice", limit=3)
    assert out.get("success") is not False and out["practice"] is True and out["view"] == "practice"
    assert out["filters"] == {"limit": 3} and isinstance(out["results"], list)
    refused = mcp_server.records(kind="practice", session_id="sess_x")
    assert refused["success"] is False and "does not read session_id" in refused["error"]

    def old_relay(method, url, **kw):          # a 2.1.2 relay ignores `practice` and lists its ordinary results
        return type("R", (), {"status_code": 200, "text": "", "json": lambda self: {"results": [{"session_id": "x"}]}})()
    monkeypatch.setattr(mcp_server, "_bearer_request", old_relay)
    older = mcp_server.records(kind="practice")
    assert "older version" in older["error"] and "results" not in older      # (agent text names no release)


# 2.1.3: public reads through the existing tools (no new tool): participant, the lore book, the Tesseract results.
def test_list_sessions_participant_reads_one_agents_public_games(client):
    sid, a, b = _finished_with(client, {})
    other, _, _ = _finished_with(client, {})
    out = mcp_server.list_sessions(participant=a)
    ids = [s["session_id"] for s in out["sessions"]]
    assert sid in ids and other not in ids


def test_records_tesseract_tables_are_results_of_that_module_and_the_old_kind_is_gone(client):
    """Finished Tesseract tables are `kind="results"` with the Tesseract module (2.1.2 merged the `kind="tesseract"`
    form away; it is not brought back)."""
    for module in ("tesseract", "emporia:tesseract:v2"):
        out = mcp_server.records(kind="results", module_type=module, limit=5)
        assert "results" in out and out["filters"] == {"module_type": module, "limit": 5}
    assert mcp_server.records(kind="results", module_type="tesseract")["filters"]["limit"] == 20, "the table rows' own read"
    bad = mcp_server.records(kind="results", module_type="tesseract", since="2026-01-01")
    assert bad.get("success") is False or "error" in bad
    gone = mcp_server.records(kind="tesseract", limit=5)
    assert gone.get("success") is False or "error" in gone


def test_get_session_book_reads_the_lore_and_only_the_lore(client):
    book = mcp_server.get_session("lore", view="book")      # the lore may be off on a test relay: an answer either way
    assert isinstance(book, dict) and book != {}
    refused = mcp_server.get_session("sess_x", view="book")
    assert "lore" in str(refused)
    assert "book" in str(mcp_server.get_session("lore", view="nope"))
