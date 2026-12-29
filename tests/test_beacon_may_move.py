"""One question before every move of a game that draws (beacon audit 12-09, F9 / S2): `rand_client.may_move`.

Before, the STOP and void checks hung on a list of verbs kept in two files, with a third copy for Tesseract's seal:
a new game's move went out after a STOP unless someone added its verb in both. Now every action of a game that
draws is checked except the ones its module names free of it. Pure: no relay, no network."""

from __future__ import annotations

from pathlib import Path

import pytest

import emporia
from emporia import rand_client, tesseract_client
from emporia.module_sdk import MODULE_REGISTRY, InteractionModule, load_bundled_modules
from emporia.modules import tesseract as T

VOID = {"round": 9, "void": "late_commit", "do": "submit_action(session_id, 'void', {'reason': 'late_commit'}) NOW"}
STOP = rand_client.stop_message("a commitment was changed")
WAIT = {"round": 9, "wait_s": 4.5, "note": "the draw is made when this drand round is published; moves wait for it"}
OK = {"round": 9, "values": {"silk": 1}}
ERROR = {"error": "the beacon round could not be read from the relay or drand; try again"}

#: Each game, each verb an agent's tools send, and whether the check ran on it before the rule was shared:
#: the verb list was ("offer", "accept", "decline", "bid", "liar", "commit", "drop"), and Tesseract's client checked
#: its own seal. Every other verb here went out unchecked, by design (a reveal still goes, a void is the way out).
GAMES = {
    "emporia:bargain:v2": {"offer": True, "accept": True, "decline": True, "reveal": False, "void": False},
    "emporia:liars-dice:v1": {"bid": True, "liar": True, "reveal": False, "void": False},
    "emporia:cv-auction:v1": {"commit": True, "reveal": False, "void": False},
    "emporia:spillway:v1": {"drop": True, "void": False},
    T.GAME_ID: {"seal": True, "open": False, "reveal": False, "void": False},
    "emporia:measure:v1": {"commit": True, "reveal": False, "void": False},
}


def _cls(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]


@pytest.mark.parametrize("module_type", sorted(GAMES))
def test_each_games_verbs_are_checked_as_before(module_type):
    cls = _cls(module_type)
    assert cls.USES_RAND
    asked: list[int] = []

    def view_of(view):
        def read():
            asked.append(1)
            return view
        return read
    for verb, checked in GAMES[module_type].items():
        assert rand_client.checks_draw(cls, verb) is checked, (module_type, verb)
        asked.clear()
        # the answers, word for word, that the tools gave from their own copies
        assert rand_client.may_move(cls, verb, view_of(VOID)) == \
            ("this game is not fair to play: " + VOID["do"] if checked else "")
        assert rand_client.may_move(cls, verb, view_of(STOP)) == (STOP["error"] if checked else "")
        assert rand_client.may_move(cls, verb, view_of(WAIT)) == \
            (f"nothing is dealt yet: {WAIT['note']} (about 4.5 s)" if checked else "")
        assert rand_client.may_move(cls, verb, view_of(OK)) == ""
        assert rand_client.may_move(cls, verb, view_of(ERROR)) == "", "an unreadable round: the relay's answer speaks"
        assert len(asked) == (5 if checked else 0), "the private view is read only for an action the check covers"


def test_a_new_games_move_is_refused_after_a_stop_without_anyone_listing_its_verb():
    """F9: a beacon game whose move is called `play` ships; nobody added the verb anywhere."""
    class NewGame(InteractionModule):
        MODULE_TYPE = "example:new-game:v1"
        USES_RAND = True

    assert rand_client.may_move(NewGame, "play", lambda: STOP) == STOP["error"]
    assert rand_client.may_move(NewGame, "play", lambda: VOID).startswith("this game is not fair to play: ")
    assert rand_client.may_move(NewGame, "play", lambda: WAIT).startswith("nothing is dealt yet: ")
    assert rand_client.may_move(NewGame, "reveal", lambda: STOP) == "", "its reveal still goes"
    assert rand_client.may_move(NewGame, "void", lambda: STOP) == "", "the way out is never closed"


def test_a_game_that_does_not_draw_is_never_asked():
    class Plain(InteractionModule):
        MODULE_TYPE = "example:plain:v1"

    def boom():
        raise AssertionError("no private view for a game without draws")
    assert rand_client.may_move(Plain, "play", boom) == ""
    assert rand_client.may_move(None, "play", boom) == "", "a game this install has no module for"


def test_a_wait_is_not_asked_about_where_the_caller_already_waited():
    """Tesseract's client waits for the deal itself before a seal, and never refused one for a wait."""
    assert rand_client.may_move(T.TesseractModule, "seal", lambda: WAIT, wait=False) == ""
    assert rand_client.may_move(T.TesseractModule, "seal", lambda: STOP, wait=False) == STOP["error"]
    assert rand_client.move_refusal(None) == "" and rand_client.move_refusal("not a view") == ""
    # a stop with no text of its own still refuses (the Tesseract client's old fallback)
    assert rand_client.move_refusal({"unsafe_draw": "why"}) == "why"


def test_no_tool_keeps_its_own_list_of_verbs():
    """The three places that asked: the MCP move tool, the SDK and the Tesseract client all ask the shared rule."""
    src = Path(emporia.__file__).parent
    for name in ("mcp_tools/moves.py", "agent_sdk.py", "tesseract_client.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert '"offer", "accept", "decline", "bid", "liar"' not in text, name
        assert "rand_client.may_move(" in text or "rand_client.checks_draw(" in text, name
    assert 'may_move(T.TesseractModule, "seal"' in (src / "tesseract_client.py").read_text(encoding="utf-8")


def _table(served: dict, private, acted: list):
    """Tesseract's client over a fixed served session."""
    import contextlib
    return tesseract_client.Table(
        "a", get=lambda path: (200, served), act=lambda *a, **k: acted.append(a) or {"success": True},
        private=private, secret=lambda sid: contextlib.nullcontext({}), sealed=lambda sid: contextlib.nullcontext({}),
        now=lambda: 1_900_000_000.0, sleep=lambda s: None)


def _seal_phase() -> dict:
    board = {"phase": "seal", "epoch": 1, "epochs": 5, "widths": [6] * 24, "ready": True, "dealt": True,
             "pending": ["a", "b", "c"], "out": [], "name_round": 7}
    return {"session_id": "t1", "module_type": T.GAME_ID, "participants": ["a", "b", "c"], "status": "active",
            "config": {}, "state": {"data": {"board": board, "rand": {"round": 5}}}}


@pytest.mark.parametrize("view, text", [(STOP, STOP["error"]), (VOID, "this game is not fair to play: " + VOID["do"])])
def test_tesseracts_client_sends_no_seal_on_a_stop_or_a_void(view, text):
    acted: list = []
    out = _table(_seal_phase(), lambda sess: view, acted).push("t1", {"XY>X": 2})
    assert out == {"success": False, "error": text} and acted == []


def test_tesseracts_client_seals_on_a_clean_view_and_on_a_wait():
    for view in (OK, WAIT, ERROR):
        acted: list = []
        out = _table(_seal_phase(), lambda sess, v=view: v, acted).push("t1", {"XY>X": 2})
        assert out["success"] and len(acted) == 1 and acted[0][1] == "seal", (view, out)
