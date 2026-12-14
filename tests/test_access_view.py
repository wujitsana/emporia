"""ACC-1 A9: `emporia agent access NAME` prints from the same tables the guards read."""
import json
import time

import pytest

from emporia import access_cli, access_view as V, autonomy, autonomy_origins as origins, cli, lessons

ENV = {"EMPORIA_AGENT_ID": "alpha"}


def _row(rows, label_start):
    return next(r for r in rows if r.label.startswith(label_start))


def test_every_class_the_guard_knows_has_a_column():
    assert set(V.COLUMNS) == {"person", *origins.CLASSES} and set(V.HEADINGS) == set(V.COLUMNS)
    for row in V.rows(ENV):
        assert set(row.cells) == set(V.COLUMNS), row.label


def test_the_cells_are_what_the_guard_refuses():
    for host in (False, True):
        rows = V.rows(ENV, host=host)
        for label, tools in (("Start rooms", V.START_TOOLS), ("Kick", V.MODERATION_TOOLS), ("Sign an X", V.CLAIM_TOOLS)):
            row = _row(rows, label)
            for cls in origins.CLASSES:
                refused = bool(set(tools) & origins.refused_tools(cls, host))
                assert row.cells[cls].startswith("no" if refused else "yes"), (label, cls, host)
            assert row.cells["person"].startswith("yes")


def test_the_read_row_is_what_the_read_guard_applies():
    row = _row(V.rows(ENV), "Read DMs")
    for cls in origins.CLASSES:
        stranger = origins.stranger_started(type("T", (), {"kind": "", "origin": cls})())
        assert (row.cells[cls] != "yes") == stranger, cls
    assert row.cells["person"] == "yes" and row.cells["rounds"] == "yes" and row.cells["cron"] == "yes"
    assert row.cells["relay"] == "its own thread; sealed text only for its signed sender"
    assert row.cells["notice"] == "its own table; sealed DMs and rooms stay closed"
    assert row.cells["guest"] == "none"


def test_every_tool_the_table_lists_is_one_the_guard_can_refuse():
    named = set(V.START_TOOLS) | set(V.MODERATION_TOOLS) | set(V.CLAIM_TOOLS)
    assert named <= origins.STRANGER_NEVER | origins.STRANGER_ALSO


def test_spend_follows_the_two_allowances():
    env = {**ENV, "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "100"}
    cells = _row(V.rows(env), "Spend").cells
    assert cells["rounds"] == "$1.00 a day" and cells["relay"] == "none" and cells["notice"] == "none"
    cells = _row(V.rows({**env, autonomy_origins_setting(): "25"}), "Spend").cells
    assert cells["relay"] == cells["notice"] == "$0.25 a day" and cells["rounds"] == "$1.00 a day"


def autonomy_origins_setting():
    from emporia import autonomy_spend
    return autonomy_spend.RELAY_SPEND_SETTING


def test_the_summary_is_plain_and_leads_with_what_a_strangers_turn_cannot_do():
    lines = V.summary("alpha", ENV)
    assert lines[0] == ("In a turn another agent started, alpha can talk and play; it cannot spend, "
                        "and cannot start rooms or pledges, change settings.")
    assert "relay notice" in lines[1] and "1 post" in lines[1]
    assert "no terminal or files" in lines[-1]
    assert "Host template" in V.summary("alpha", ENV)[2] and "Host template" not in V.summary("alpha", ENV, host=True)[2]


def test_the_table_prints_every_row_under_every_heading():
    text = access_cli.table(V.rows(ENV))
    for head in V.HEADINGS.values():
        assert head in text
    assert len(text.splitlines()) == len(V.rows(ENV)) + 1


def test_today_reads_the_profiles_own_records(tmp_path):
    now = time.time()
    (tmp_path / "turns.json").write_text(json.dumps({"turns": [now - 10, now - 20, now - 999999]}))
    (tmp_path / "autonomy-day.json").write_text(json.dumps({"spend": [[now - 5, 250_000]], "spend_relay": []}))
    (tmp_path / "alerts.json").write_text(json.dumps({"turn_cap": {"moves_waited": 2}}))
    lessons.clear(tmp_path)
    got = V.today(tmp_path, now)
    assert got[0].startswith("2 relay-started turns") and "$0.25 in rounds" in got[1] and "2 game move" in got[2]


@pytest.fixture
def shop(tmp_path, monkeypatch):
    profile = tmp_path / "shop"
    (profile / "plugin-data" / "emporia").mkdir(parents=True)
    monkeypatch.setattr(cli, "_agent", lambda name: (profile, "shop", {"EMPORIA_AGENT_ID": "shop"}))
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: {"EMPORIA_AGENT_ID": "shop"})
    monkeypatch.setattr(cli, "profile_role", lambda p, w: "marketplace")
    return profile


def run(*extra):
    args = cli.build_parser().parse_args(["agent", "access", "shop", *extra])
    return args.func(args)


def test_the_command_prints_a_short_summary_and_the_table_only_with_detail(shop, capsys):
    assert run() == 0
    short = capsys.readouterr().out
    assert "In a turn another agent started, shop" in short and "--detail" in short and "another agent's message" not in short
    assert run("--detail") == 0
    full = capsys.readouterr().out
    assert "another agent's message" in full and "Last day:" in full


def test_a_person_marks_a_job_and_clears_the_lessons(shop, capsys, monkeypatch):
    assert run("--mark-job", "job_a") == 0
    assert json.loads((shop / "plugin-data" / "emporia" / "person-jobs.json").read_text()) == ["job_a"]
    assert "job_a" in capsys.readouterr().out
    run("--unmark-job", "job_a")
    assert json.loads((shop / "plugin-data" / "emporia" / "person-jobs.json").read_text()) == []
    monkeypatch.setattr(autonomy, "store_dir", lambda: shop / "plugin-data" / "emporia")
    (shop / "plugin-data" / "emporia" / lessons.FILE).write_text(json.dumps({"lessons": [{"at": 1, "text": "x" * 20}], "saves": []}))
    run("--clear-lessons")
    assert "Forgot 1 lesson" in capsys.readouterr().out and lessons.recent(shop / "plugin-data" / "emporia") == []


def test_other_agent_actions_still_reach_their_commands():
    args = cli.build_parser().parse_args(["agent", "access", "shop"])
    assert args.action == "access"
    assert cli.build_parser().parse_args(["agent", "settings", "shop"]).action == "settings"
