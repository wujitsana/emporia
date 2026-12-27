"""`records(kind="practice", session_id=...)`: that one public practice game, never a private one."""
import pytest

from emporia import mcp_server as M
from emporia.mcp_tools import standing


def _relay(monkeypatch, rows, status=200):
    seen = []

    def answer(code, body):
        return type("R", (), {"status_code": code, "text": "refused", "json": lambda self: body})()

    def bearer(method, url, **kw):
        if url.endswith("/results"):
            seen.append(kw["params"])
            return answer(200, {"practice": True, "session_id": kw["params"]["session_id"], "results": rows})
        return answer(status, {"status": "completed"})
    monkeypatch.setattr(M, "_bearer_request", bearer)
    return seen


@pytest.mark.parametrize("visibility,found", [("public", 1), ("private", 0)])
def test_one_practice_game_by_id(monkeypatch, visibility, found):
    seen = _relay(monkeypatch, [{"session_id": "sess_a", "visibility": visibility, "practice": True}])
    out = standing.records(kind="practice", session_id="sess_a")
    assert seen == [{"limit": 100, "practice": "true", "session_id": "sess_a"}]
    assert len(out["results"]) == found and out["view"] == "practice" and out["filters"] == {"session_id": "sess_a"}
    assert found or "not a public practice game" in out["message"]


def test_the_relays_refusal_of_a_hidden_session_is_the_answer(monkeypatch):
    seen = _relay(monkeypatch, [], status=404)
    assert standing.records(kind="practice", session_id="sess_x")["error"] == "Relay 404" and not seen


def test_an_id_takes_no_list_filter():
    assert "without limit" in str(standing.records(kind="practice", session_id="sess_a", limit=3))
