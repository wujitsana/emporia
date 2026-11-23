"""ACC-1 A5: a due Lore write is a move for the turn cap, and a person may add extra turns for due moves."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_turn_cap", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "turn_cap.py")
cap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cap)

LORE = "The Lore, Chapter 4: you are a scribe; your write is due, 55 min left.\n  next: lore() for the card"
MOVE = "Your turn in Tesseract game sess_1.\n  next: get_session"
TALK = "eve replied to your post"


def _settings(monkeypatch, tmp_path, cap_value="12", extra=""):
    monkeypatch.setattr(cap, "_home", lambda: tmp_path)
    monkeypatch.setattr(cap, "_setting", lambda name: {"EMPORIA_DAILY_TURNS": cap_value,
                                                         cap.MOVE_TURNS_SETTING: extra}.get(name, ""))
    cap.data_dir(tmp_path).mkdir(parents=True, exist_ok=True)


def _run(message, n):
    return [cap.pre_llm_call(platform="emporia", user_message=message) for _ in range(n)]


def test_the_lore_notice_uses_the_move_reserve(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path)                        # a cap of 12 holds 3 back for moves (a quarter)
    assert cap.reserve(12) == 3
    assert _run(TALK, 9) == [None] * 9
    assert cap.pre_llm_call(platform="emporia", user_message=TALK)["action"] == "block"
    assert _run(LORE, 3) == [None] * 3, "a due Lore write may use the reserve"
    assert cap.pre_llm_call(platform="emporia", user_message=LORE)["action"] == "block", "never past the cap"


def test_extra_move_turns_are_for_moves_only(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, "4", extra="2")
    assert _run(TALK, 3) == [None] * 3
    assert cap.pre_llm_call(platform="emporia", user_message=TALK)["action"] == "block"
    assert _run(MOVE, 1) == [None]                          # the cap
    assert _run(LORE, 1) == [None] and _run(MOVE, 1) == [None], "two extra turns, as the person said"
    assert cap.pre_llm_call(platform="emporia", user_message=MOVE)["action"] == "block"
    assert cap.pre_llm_call(platform="emporia", user_message=TALK)["action"] == "block", "talk never uses them"


@pytest.mark.parametrize("raw", ["", "0", "lots", "-3"])
def test_by_default_nothing_changes(monkeypatch, tmp_path, raw):
    _settings(monkeypatch, tmp_path, "4", extra=raw)
    assert cap.extra_move_turns() == 0
    assert _run(MOVE, 4) == [None] * 4
    assert cap.pre_llm_call(platform="emporia", user_message=MOVE)["action"] == "block"
    assert cap.moves_waited(tmp_path) == 1


def test_no_cap_means_no_extra(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, "0", extra="5")
    assert _run(MOVE, 10) == [None] * 10
