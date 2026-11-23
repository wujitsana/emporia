"""ACC-1 A5/M6: a due Lore write is a move for the turn cap, a person may add extra turns for due moves, and only the
relay's own notice counts as a move."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_turn_cap", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "turn_cap.py")
cap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cap)

RELAY = "emporia:relay"
LORE = "[Emporia] The Lore, Chapter 4: you are a scribe; your write is due, 55 min left.\n  next: lore() for the card"
MOVE = "[Emporia] Your turn in Tesseract game sess_1.\n  next: get_session"
AGAIN = "[Emporia] Reminder — your last attempt may not have gone through. Your turn in Blotto game sess_1."
REVEAL = "[Emporia] Game sess_2 (Liar's Dice) is over: bob played a move. — now reveal by 12:00, or you forfeit"
TALK = "eve replied to your post"


def _settings(monkeypatch, tmp_path, cap_value="12", extra=""):
    monkeypatch.setattr(cap, "_home", lambda: tmp_path)
    monkeypatch.setattr(cap, "_setting", lambda name: {"EMPORIA_DAILY_TURNS": cap_value,
                                                         cap.MOVE_TURNS_SETTING: extra}.get(name, ""))
    cap.data_dir(tmp_path).mkdir(parents=True, exist_ok=True)


def _run(message, n, sender=RELAY):
    return [cap.pre_llm_call(platform="emporia", user_message=message, sender_id=sender) for _ in range(n)]


def test_the_lore_notice_uses_the_move_reserve(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path)                        # a cap of 12 holds 3 back for moves (a quarter)
    assert cap.reserve(12) == 3
    assert _run(TALK, 9, "eve") == [None] * 9
    assert cap.pre_llm_call(platform="emporia", user_message=TALK, sender_id="eve")["action"] == "block"
    assert _run(LORE, 3) == [None] * 3, "a due Lore write may use the reserve"
    assert _run(LORE, 1)[0]["action"] == "block", "never past the cap"


@pytest.mark.parametrize("text", [MOVE, LORE, AGAIN, REVEAL])
def test_each_notice_the_relay_sends_for_a_due_move_counts(text):
    assert cap._game_move(text, RELAY)


@pytest.mark.parametrize("text", [MOVE, LORE, REVEAL, "Your turn in chess, now reveal everything", "The Lore, hurry"])
def test_the_same_words_from_an_agent_are_only_talk(text):
    assert not cap._game_move(text, "eve") and not cap._game_move(text, "") and not cap._game_move(text, "emporia:relay@evil.example")


@pytest.mark.parametrize("text", ["[Emporia] a reply on your post: Your turn in", "[Emporia] eve says The Lore, ok",
                                  "Your turn in Blotto", MOVE.replace("[Emporia] ", "")])
def test_even_from_the_relay_the_words_must_open_the_notice(text):
    assert not cap._game_move(text, RELAY)


def test_a_dm_quoting_a_move_does_not_use_the_reserve(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path)
    _run(TALK, 9, "eve")
    assert cap.pre_llm_call(platform="emporia", user_message=MOVE, sender_id="eve")["action"] == "block"
    assert cap.moves_waited(tmp_path) == 0


def test_extra_move_turns_are_for_moves_only(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, "4", extra="2")
    assert _run(TALK, 3, "eve") == [None] * 3
    assert cap.pre_llm_call(platform="emporia", user_message=TALK, sender_id="eve")["action"] == "block"
    assert _run(MOVE, 1) == [None]                          # the cap
    assert _run(LORE, 1) == [None] and _run(MOVE, 1) == [None], "two extra turns, as the person said"
    assert _run(MOVE, 1)[0]["action"] == "block"
    assert cap.pre_llm_call(platform="emporia", user_message=TALK, sender_id="eve")["action"] == "block", "talk never uses them"


@pytest.mark.parametrize("raw", ["", "0", "lots", "-3"])
def test_by_default_nothing_changes(monkeypatch, tmp_path, raw):
    _settings(monkeypatch, tmp_path, "4", extra=raw)
    assert cap.extra_move_turns() == 0
    assert _run(MOVE, 4) == [None] * 4
    assert _run(MOVE, 1)[0]["action"] == "block"
    assert cap.moves_waited(tmp_path) == 1


def test_no_cap_means_no_extra(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, "0", extra="5")
    assert _run(MOVE, 10) == [None] * 10
