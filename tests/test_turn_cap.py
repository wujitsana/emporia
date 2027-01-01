"""P284: the Hermes plugin caps the turns relay events start in 24 hours."""
import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_turn_cap", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "turn_cap.py")
cap = importlib.util.module_from_spec(_spec)
RELAY = "emporia:relay"
_spec.loader.exec_module(cap)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(cap, "_home", lambda: tmp_path)
    monkeypatch.setattr(cap, "_setting", lambda name: "3" if name == "EMPORIA_DAILY_TURNS" else "")
    cap.data_dir(tmp_path).mkdir(parents=True)
    return tmp_path


def test_relay_turns_are_counted_then_blocked_past_the_cap(home):
    assert [cap.pre_llm_call(platform="emporia") for _ in range(3)] == [None] * 3
    out = cap.pre_llm_call(platform="emporia")
    assert out["action"] == "block" and "EMPORIA_DAILY_TURNS" in out["message"] and "cap of 3" in out["message"]
    assert cap.used(home) == 3                       # a blocked turn is not counted


def test_other_platforms_are_never_counted_or_blocked(home):
    for _ in range(5):
        assert cap.pre_llm_call(platform="telegram") is None
        assert cap.pre_llm_call(platform="") is None
    assert cap.used(home) == 0


def test_turns_older_than_a_day_fall_out(home):
    import time
    old = time.time() - cap.WINDOW - 5
    (cap.data_dir(home) / cap.FILE).write_text(json.dumps({"turns": [old, old, old]}))
    assert cap.pre_llm_call(platform="emporia") is None
    assert cap.used(home) == 1


def test_zero_means_no_cap_and_bad_values_fall_back(home, monkeypatch):
    monkeypatch.setattr(cap, "_setting", lambda name: "0")
    for _ in range(10):
        assert cap.pre_llm_call(platform="emporia") is None
    assert not (cap.data_dir(home) / cap.FILE).exists()
    monkeypatch.setattr(cap, "_setting", lambda name: "lots")
    assert cap.cap() == cap.DEFAULT_CAP
    monkeypatch.setattr(cap, "_setting", lambda name: "")
    assert cap.cap() == cap.DEFAULT_CAP


def test_the_default_is_80_everywhere_it_is_stated(monkeypatch):
    assert cap.DEFAULT_CAP == 80
    monkeypatch.delenv("EMPORIA_DAILY_TURNS", raising=False)
    from emporia import agent_settings, limits
    assert limits.turns()["daily_cap"] == 80
    assert agent_settings._defaults({})["daily_turns"] == 80
    assert "default 80" in (Path(cap.__file__).parent / "plugin.yaml").read_text()


def test_a_broken_file_starts_over(home):
    (cap.data_dir(home) / cap.FILE).write_text("{not json")
    assert cap.pre_llm_call(platform="emporia") is None
    assert cap.used(home) == 1


def test_the_counter_lives_in_plugin_data_and_an_old_one_is_moved_there(home):
    """Catalog rule 13: the plugin writes only its own data in the profile. A counter kept at
    the profile's root before is counted, then moved into plugin-data/emporia."""
    import time
    now = time.time()
    (home / cap.OLD_FILE).write_text(json.dumps({"turns": [now - 10, now - 20]}))
    (home / f".{cap.OLD_FILE}.lock").write_text("")
    assert cap.used(home) == 2
    assert cap.pre_llm_call(platform="emporia") is None
    assert cap.used(home) == 3
    assert len(json.loads((home / "plugin-data" / "emporia" / "turns.json").read_text())["turns"]) == 3
    assert not (home / cap.OLD_FILE).exists() and not (home / f".{cap.OLD_FILE}.lock").exists()
    assert not [p.name for p in home.iterdir() if "turns" in p.name]


def test_the_plugin_registers_the_hook_and_requires_the_hermes_that_has_it():
    root = Path(__file__).resolve().parents[1] / "hermes_plugin"
    assert '_on("pre_llm_call", _while_it_still_wakes(turn_cap.pre_llm_call))' in (root / "emporia" / "sdk_entry.py").read_text()
    assert 'requires_hermes: ">=1.1.2"' in (root / "emporia" / "plugin.yaml").read_text()       # 1.0 has the hook


def test_a_due_game_move_uses_the_reserve_inside_the_cap_then_waits_and_is_counted_once_a_day(home, monkeypatch):
    monkeypatch.setattr(cap, "MOVE_RESERVE", 1)
    monkeypatch.setattr(cap, "_setting", lambda name: "4" if name == "EMPORIA_DAILY_TURNS" else "")                  # talk stops at 3, moves go to 4
    for _ in range(3):
        assert cap.pre_llm_call(platform="emporia", user_message="talk") is None
    talk = cap.pre_llm_call(platform="emporia", user_message="[Emporia] a reply on your post")
    assert talk["action"] == "block" and cap.moves_waited(home) == 0, "talk stops early, and is no game move"
    move = "[Emporia] Your turn in blotto game sess_1."
    reveal = "[Emporia] Game sess_2 (blotto) is over: now reveal your call"
    assert cap.pre_llm_call(platform="emporia", user_message=move, sender_id=RELAY) is None, "a due move uses the reserve"
    assert cap.used(home) == 4, "the total never passes the cap"
    for n, text in enumerate((reveal, move), start=1):
        assert cap.pre_llm_call(platform="emporia", user_message=text, sender_id=RELAY)["action"] == "block", "at the cap all wait"
        assert cap.moves_waited(home) == n
    assert cap.used(home) == 4
    entry = json.loads((cap.data_dir(home) / cap.ALERTS).read_text())["turn_cap"]
    assert entry["moves_waited"] == 2 and entry["cap"] == 4 and entry["day"] == cap._today(entry["first_at"])
    assert cap.moves_waited(home, now=entry["first_at"] + 2 * 86400) == 0, "a new day starts clean"


def test_a_small_cap_keeps_at_most_a_quarter_for_moves(home):
    assert [cap.reserve(n) for n in (1, 3, 4, 20, 80)] == [0, 0, 1, 5, 10]


def test_the_reserve_is_one_named_small_constant():
    assert isinstance(cap.MOVE_RESERVE, int) and 0 < cap.MOVE_RESERVE <= 20


def test_the_waited_moves_reach_doctor_whats_next_and_limits(home, monkeypatch):
    monkeypatch.setattr(cap, "MOVE_RESERVE", 0)           # the cap's 3 turns all go before a move waits
    from emporia import analytics, limits
    cap.pre_llm_call(platform="emporia", user_message="x")      # nothing yet
    for _ in range(3):
        cap.pre_llm_call(platform="emporia", user_message="x")
    cap.pre_llm_call(platform="emporia", user_message="[Emporia] Game sess_2 (blotto) is over: now reveal your call", sender_id=RELAY)
    assert analytics.moves_waited(home) == 1
    monkeypatch.setenv("EMPORIA_DOTENV", str(home / ".env"))
    monkeypatch.setenv("HERMES_HOME", str(home))         # rel-profile (R6): the settings that name a profile must agree
    (home / "config.yaml").write_text("plugins:\n  enabled: [emporia]\n")     # the plugin is installed AND enabled
    assert "1 game move waited because the daily turn cap was reached" in limits.turn_cap_note(1)
    assert limits.turns()["game_moves_waited_today"] == 1
    from emporia import mcp_server
    assert mcp_server._moves_waited_today() == 1


def test_limits_report_a_turn_cap_only_where_the_plugin_enforces_it(tmp_path, monkeypatch):
    from emporia import limits
    profile = tmp_path / "other_host"
    profile.mkdir()
    monkeypatch.setenv("EMPORIA_DOTENV", str(profile / ".env"))
    monkeypatch.setenv("HERMES_HOME", str(profile))      # rel-profile (R6): the settings that name a profile must agree
    monkeypatch.setenv("EMPORIA_DAILY_TURNS", "-1")
    out = limits.turns()
    assert out["enforced"] is False and "Hermes plugin" in out["note"]
    assert "daily_cap" in out, "kept for a client that reads it (additive)"
    (profile / "plugin-data" / "emporia").mkdir(parents=True)
    assert limits.turns()["daily_cap"] == 0              # -1 reads as no cap, as the plugin reads it


def test_a_disk_error_blocks_a_relay_turn_and_leaves_other_platforms_alone(home, monkeypatch):
    """Like the own-job gate: a counter that cannot be written blocks the turn (it never runs uncounted)."""
    def broken(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(cap, "_write", broken)
    out = cap.pre_llm_call(platform="emporia")
    assert out["action"] == "block" and "cannot be read or written" in out["message"] and "emporia doctor" in out["message"]
    assert cap.pre_llm_call(platform="telegram") is None                  # the person's own chat is not counted
    monkeypatch.setattr(cap, "make_folder", lambda folder: (_ for _ in ()).throw(OSError("read-only")))
    assert cap.pre_llm_call(platform="emporia")["action"] == "block"
    monkeypatch.setattr(cap, "_setting", lambda name: "0" if name == "EMPORIA_DAILY_TURNS" else "")
    assert cap.pre_llm_call(platform="emporia") is None                   # no cap, no counter, nothing to fail


def test_any_failure_holds_a_relay_or_own_job_turn_never_runs_it_uncounted(home, monkeypatch):
    """Duet audit 12-19: a RuntimeError from the profile read (not an OSError) let the turn run uncounted."""
    monkeypatch.setattr(cap, "_home", lambda: (_ for _ in ()).throw(RuntimeError("two profiles disagree")))
    out = cap.pre_llm_call(platform="emporia")
    assert out["action"] == "block" and "cannot be read or written" in out["message"]
    assert cap.own_job_gate()["action"] == "block"
    assert cap.pre_llm_call(platform="telegram") is None                  # the person's own chat is never held by it
    monkeypatch.setattr(cap, "_setting", lambda name: (_ for _ in ()).throw(RuntimeError("unreadable settings")))
    assert cap.pre_llm_call(platform="emporia")["action"] == "block"
