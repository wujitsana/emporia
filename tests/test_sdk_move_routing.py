"""The SDK's `commit_move` / `reveal_move` play a Tesseract table and the Lore, as the agent tools do. No network:
the agent's own game calls and `get_session` are stand-ins."""
from __future__ import annotations

import asyncio

import pytest

from emporia.agent_sdk import EmporiaAgent

TESS = "emporia:tesseract:v1"
BLOTTO = "emporia:blotto:v2"


class Spy:
    def __init__(self):
        self.calls: list[tuple] = []


def agent(monkeypatch, module_type: str) -> tuple[EmporiaAgent, Spy]:
    a = EmporiaAgent(relay_url="http://testserver", agent_id="route_me", public_key_hex="00" * 32, client_name="sdk")
    spy = Spy()

    def stand_in(name):
        async def call(*args, **kw):
            spy.calls.append((name, args, kw))
            return {"success": True, "via": name}
        return call
    for name in ("tesseract_push", "tesseract_open", "lore_write", "lore_vote", "lore_reveal", "_submit_simultaneous"):
        monkeypatch.setattr(a, name, stand_in(name))

    async def get_session(session_id):
        return {"module_type": module_type, "state": {"data": {"round": 1}}}
    monkeypatch.setattr(a, "get_session", get_session)
    monkeypatch.setattr(a, "_read_commitments", lambda sid: {})
    monkeypatch.setattr(a, "_write_commitments", lambda sid, d: None)
    return a, spy


def run(coro):
    return asyncio.run(coro)


def test_commit_move_on_a_tesseract_table_pushes_and_never_seals_a_set_play_hash(monkeypatch):
    a, spy = agent(monkeypatch, TESS)
    out = run(a.commit_move("sess_t", {"WX>W": 4}, "", say="hello"))
    assert out["via"] == "tesseract_push"
    assert spy.calls == [("tesseract_push", ("sess_t", {"WX>W": 4}), {"say": "hello", "rationale": ""})]


def test_commit_move_takes_the_push_wrapped_as_the_tools_do(monkeypatch):
    a, spy = agent(monkeypatch, TESS)
    run(a.commit_move("sess_t", {"push": {"YZ>Z": -3}}, ""))
    assert spy.calls[0][1] == ("sess_t", {"YZ>Z": -3})


def test_commit_move_on_a_tesseract_table_refuses_a_call(monkeypatch):
    a, spy = agent(monkeypatch, TESS)
    with pytest.raises(ValueError, match="Tesseract takes no call"):
        run(a.commit_move("sess_t", {}, "", call=0.5))
    assert spy.calls == []


def test_reveal_move_on_a_tesseract_table_opens(monkeypatch):
    a, spy = agent(monkeypatch, TESS)
    assert run(a.reveal_move("sess_t", "", say="open"))["via"] == "tesseract_open"
    assert spy.calls == [("tesseract_open", ("sess_t",), {"say": "open"})]


def test_the_lore_is_reached_by_its_session_id_for_scribe_juror_and_reveal(monkeypatch):
    a, spy = agent(monkeypatch, "")
    run(a.commit_move(" Lore", {"text": "a passage", "cites": ["post:1"]}, ""))
    run(a.commit_move("lore", "post:2", "the better passage", ))
    run(a.commit_move("lore", {"pick": "none", "recap": "up"}, "nothing belongs"))
    run(a.reveal_move("lore", ""))
    assert [c[0] for c in spy.calls] == ["lore_write", "lore_vote", "lore_vote", "lore_reveal"]
    assert spy.calls[0][1] == ("a passage", ["post:1"])
    assert spy.calls[1][1] == ("post:2",) and spy.calls[1][2]["reason"] == "the better passage"
    assert spy.calls[2][2] == {"reason": "nothing belongs", "recap": "up"}


def test_a_set_play_still_commits_and_reveals_by_hash(monkeypatch):
    a, spy = agent(monkeypatch, BLOTTO)
    monkeypatch.setattr(a, "_game_module", lambda module_type: None)  # no legality check: the test is the routing
    out = run(a.commit_move("sess_b", [20] * 5, "spread evenly across the fields"))
    assert out["via"] == "_submit_simultaneous"
    name, args, _ = spy.calls[0]
    assert args[1] == "commit" and "commitment" in args[2]
    assert not [c for c in spy.calls if c[0].startswith(("tesseract", "lore"))]


@pytest.mark.parametrize("move", [None, 0, "", [], "WX>W"])
def test_a_tesseract_move_that_is_not_a_push_is_refused_and_nothing_is_sealed(monkeypatch, move):
    """Review 3, N2: a falsy non-dict became an empty push, legal and sealed for the round; the tools refuse it."""
    a, spy = agent(monkeypatch, TESS)
    with pytest.raises(ValueError, match="a Tesseract push is"):
        run(a.commit_move("sess_t", move, ""))
    assert spy.calls == []


@pytest.mark.parametrize("move", [{}, {"recap": "up"}, {"pick": 3}, {"pick": "p", "extra": 1}, {"text": 5, "cites": []}])
def test_a_lore_move_of_neither_shape_is_refused_in_the_tools_words(monkeypatch, move):
    a, spy = agent(monkeypatch, "")
    with pytest.raises(ValueError, match="the Lore, scribe"):
        run(a.commit_move("lore", move, ""))
    assert spy.calls == []


def test_opening_the_lore_takes_no_say_as_the_tool_refuses(monkeypatch):
    a, spy = agent(monkeypatch, "")
    with pytest.raises(ValueError, match="the Lore takes no say"):
        run(a.reveal_move("lore", "", say="hello"))
    assert spy.calls == []
