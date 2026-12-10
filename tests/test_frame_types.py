"""The one table of frame types (`frame_types.py`): its shape, the files derived from it, and what it lets wake a turn.

`tests/test_frame_registry.py` holds the values every derived set must keep; this file holds the table's own rules."""
import importlib.util
from pathlib import Path

from emporia import frame_types, limits, playbook, wake
from emporia.plugins.platforms.emporia import frames

ROOT = Path(__file__).resolve().parent.parent


def _generator():
    spec = importlib.util.spec_from_file_location("build_plugin_tables", ROOT / "scripts" / "build_plugin_tables.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_generated_wake_table_is_what_the_script_writes():
    committed = (ROOT / "hermes_plugin" / "emporia" / "_wake_table.py").read_text(encoding="utf-8")
    assert committed == _generator().render(), (
        "frame_types.py or wake.py changed: run `.venv/bin/python scripts/build_plugin_tables.py --write`")


def test_every_entry_is_well_formed():
    for name, f in frame_types.FRAME_TYPES.items():
        assert f.group in frame_types.GROUPS, name
        assert f.wakes_in in ((), ("open",), ("direct", "open")), name   # admits() never reads wakes_in for open
        assert "direct" not in f.wakes_in or f.group in ("game", "talk", "relay_talk"), name
        assert (f.group == "silent") == (not f.wakes_in), name   # silent frames wake no one, and only they
        assert f.group != "talk" or f.cooldown, name


def test_every_type_the_table_knows_has_a_notice_builder_and_the_reverse():
    assert set(frames._BUILDERS) == set(frame_types.FRAME_TYPES)


def test_the_game_frames_names_point_at_their_own_registry_names():
    assert wake.WAKE_GAME_FRAMES is frame_types.WAKE_GAME_FRAMES
    assert playbook.GAME_LINE_FRAMES is frame_types.GAME_LINE_FRAMES
    assert limits.LINE_FRAMES is frame_types.LINE_FRAMES


def test_no_listed_sender_means_a_stranger_wakes_only_what_the_table_says():
    for mode in wake.MODES:
        for t in frame_types.FRAME_TYPES:
            woke = wake.admits(mode, t, "stranger")
            want = mode == "open" and t not in frame_types.NEVER_WAKES or (
                mode == "direct" and "direct" in frame_types.FRAME_TYPES[t].wakes_in)
            assert woke == want, (mode, t)


def test_a_type_the_table_does_not_know_wakes_a_stranger_only_in_open_mode():
    assert not wake.admits("direct", "surprise", "stranger")
    assert not wake.admits("closed", "surprise", "stranger")
    assert wake.admits("open", "surprise", "stranger")


def test_table_talk_and_the_agents_own_game_wake_no_one_in_any_mode():
    for mode in wake.MODES:
        for sender in ("stranger", "friend", wake.RELAY_SENDER):
            for t in ("game_chat", "session_created"):
                assert not wake.admits(mode, t, sender, frozenset({"friend", wake.RELAY_SENDER})), (mode, t, sender)


def test_direct_is_game_plus_talk_and_strangers_direct_wakes_are_capped_or_named():
    assert frame_types.DIRECT_FRAMES == frame_types.WAKE_GAME_FRAMES | frame_types.TALK_FRAMES
    # a new direct-waking type must be capped or added here on purpose; `session_invite` is capped since the games
    # audit of 12-10 (any registered agent can send one by naming the agent in a game)
    assert {"challenge_declined"} == frame_types.DIRECT_FRAMES - frame_types.CAPPED_FRAMES
