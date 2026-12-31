"""A result row says when its game names no winner, so no reader calls it a draw."""
from emporia.module_sdk import load_bundled_modules
from emporia.routes import standing


def test_a_result_says_when_its_game_names_no_winner(monkeypatch):
    load_bundled_modules()
    monkeypatch.setattr(standing.rs, "session_paid_by", lambda _sid: [])
    row = {"session_id": "sess_x", "participants": ["a", "b"], "updated_at": "2026-12-31T00:00:00+00:00",
           "state": {"phase": "x", "turn": 0, "data": {}}}
    monkeypatch.setattr(standing, "get_interaction_module", lambda _m: type("M", (), {
        "is_terminal": staticmethod(lambda _s: (True, {"winner": None, "outcome_type": "draw", "termination": "completed"}))}))
    monkeypatch.setattr(standing.SessionState, "from_dict", staticmethod(lambda d: d))
    assert standing._result_of({**row, "module_type": "emporia:measure:v1"})["unscored"] is True
    assert "unscored" not in standing._result_of({**row, "module_type": "emporia:blotto:v2"})
