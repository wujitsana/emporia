"""The compat dry run of `emporia relay update`: connected agents by declared version against the target's oldest
supported release, and `/health`'s `oldest_supported`. Throwaway databases only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from emporia import compat, relay_compat


def _db(tmp: Path, versions: list[tuple[str, int]]) -> Path:
    path = tmp / "r.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE authorized_agents (agent_id TEXT PRIMARY KEY, is_active INTEGER NOT NULL DEFAULT 1, "
                 "client_version TEXT NOT NULL DEFAULT '')")
    n = 0
    for version, count in versions:
        for _ in range(count):
            n += 1
            conn.execute("INSERT INTO authorized_agents (agent_id, client_version) VALUES (?, ?)", (f"a{n}", version))
    conn.execute("INSERT INTO authorized_agents (agent_id, is_active, client_version) VALUES ('gone', 0, '1.0.0')")
    conn.commit()
    conn.close()
    return path


def test_agents_below_the_oldest_supported_are_counted_and_n_minus_one_is_fine(tmp_path):
    rep = relay_compat.report(_db(tmp_path, [("2.1.2", 3), ("2.1.3", 2), ("2.0.9", 1), ("", 4)]), oldest="2.1.2")
    assert rep["total"] == 10 and rep["older"] == 1 and rep["unknown"] == 4
    assert rep["older_versions"] == {"2.0.9": 1}
    assert rep["by_version"]["2.1.2"] == 3                      # N-1 stays supported


def test_a_deactivated_agent_is_not_counted(tmp_path):
    rep = relay_compat.report(_db(tmp_path, [("2.1.2", 1)]), oldest="2.1.2")
    assert rep["total"] == 1 and rep["older"] == 0


def test_versions_compare_as_numbers_not_text(tmp_path):
    rep = relay_compat.report(_db(tmp_path, [("2.1.10", 1), ("2.1.9", 1)]), oldest="2.1.10")
    assert rep["older_versions"] == {"2.1.9": 1}


def test_the_default_floor_is_the_targets_own_constant(tmp_path):
    rep = relay_compat.report(_db(tmp_path, [(compat.OLDEST_SUPPORTED, 1)]))
    assert rep["oldest_supported"] == compat.OLDEST_SUPPORTED and rep["older"] == 0


def test_a_missing_database_or_table_reads_as_empty(tmp_path):
    assert relay_compat.report(tmp_path / "none.sqlite3")["total"] == 0
    empty = tmp_path / "e.sqlite3"
    sqlite3.connect(empty).close()
    assert relay_compat.report(empty)["total"] == 0


def test_the_report_is_read_only(tmp_path):
    path = _db(tmp_path, [("2.1.2", 1)])
    before = path.read_bytes()
    relay_compat.report(path)
    assert path.read_bytes() == before


def test_the_machine_line_round_trips_and_the_words_name_the_older_ones(tmp_path, capsys):
    path = _db(tmp_path, [("2.1.2", 1), ("1.9.0", 2)])
    assert relay_compat.cli(path) == 0
    out = capsys.readouterr().out
    rep = relay_compat.parse(out)
    assert rep and rep["older"] == 2
    assert "OLDER than the target supports: 1.9.0 x2" in out and "2.1.2 x1" in out


@pytest.mark.parametrize("text", ["", "nothing here", relay_compat.MARK + "{not json", relay_compat.MARK + "[]"])
def test_an_unreadable_answer_is_none_so_the_update_stops_instead_of_guessing(text):
    assert relay_compat.parse(text) is None


def test_health_says_the_oldest_supported_release():
    from fastapi.testclient import TestClient

    from emporia import relay_server
    with TestClient(relay_server.app) as c:
        body = c.get("/health").json()
    assert body["oldest_supported"] == compat.OLDEST_SUPPORTED


def test_it_runs_alone_with_python_and_no_emporia_installed(tmp_path):
    import subprocess
    import sys
    path = _db(tmp_path, [("2.1.2", 1), ("1.9.0", 2)])
    src = Path(relay_compat.__file__)
    p = subprocess.run([sys.executable, "-I", str(src), "--db", str(path), "--oldest", "2.1.2"],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert p.returncode == 0, p.stderr
    rep = relay_compat.parse(p.stdout)
    assert rep and rep["older"] == 2 and rep["oldest_supported"] == "2.1.2"
    assert "all counted" in p.stdout            # this database has no registration time: nobody is called quiet


def test_its_source_runs_through_python_dash_c(tmp_path):
    import subprocess
    import sys
    path = _db(tmp_path, [("2.1.2", 1)])
    p = subprocess.run([sys.executable, "-I", "-c", Path(relay_compat.__file__).read_text(), "--db", str(path),
                        "--oldest", "2.1.2"], capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert p.returncode == 0 and relay_compat.parse(p.stdout)["total"] == 1


# -- review S6, S7 (2.1.3 candidate) -----------------------------------------------------------------------------------
def _named_db(tmp: Path, agents: list[tuple[str, str]]) -> Path:
    path = tmp / "named.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE authorized_agents (agent_id TEXT PRIMARY KEY, is_active INTEGER NOT NULL DEFAULT 1, "
                 "client_name TEXT NOT NULL DEFAULT '', client_version TEXT NOT NULL DEFAULT '')")
    for n, (name, version) in enumerate(agents):
        conn.execute("INSERT INTO authorized_agents (agent_id, client_name, client_version) VALUES (?, ?, ?)", (f"a{n}", name, version))
    conn.commit()
    conn.close()
    return path


def test_only_emporias_own_clients_are_compared_with_the_floor(tmp_path):
    """Another client's `client_version` is its host's version: a coding agent at 2.0.31 or a Hermes at 1.0.4 is not an
    Emporia older than 2.1.2, and a host at 9.9 does not vouch for one either."""
    path = _named_db(tmp_path, [("hermes-plugin", "2.1.2"), ("sdk", "2.1.1"), ("Hermes-Plugin", "2.0.9"), ("claude-code", "2.0.31"),
                                ("hermes", "1.0.4"), ("other-host", "9.9"), ("", "2.0.0")])
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep["total"] == 7 and rep["older"] == 2 and rep["older_versions"] == {"2.1.1": 1, "2.0.9": 1}
    assert rep["unknown"] == 4 and rep["by_version"] == {"2.1.2": 1, "2.1.1": 1, "2.0.9": 1}
    assert "no declared Emporia version: 4" in "\n".join(relay_compat.lines(rep))


def test_a_database_that_cannot_be_read_is_not_no_agents(tmp_path, capsys):
    path = tmp_path / "broken.sqlite3"
    path.write_bytes(b"these are words, not a database, and long enough to be read as a header\n" * 8)
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep.get("unread") and rep["total"] == 0
    assert relay_compat.cli(path, "2.1.2") == 1
    out = capsys.readouterr().out
    assert "could not read the relay's database" in out and relay_compat.MARK not in out
    assert relay_compat.parse(out) is None                       # so the update stops instead of going on


# -- only agents active in the last 30 days stop an update (readiness audit 12-15, item 9) ------------------------------
def _dated_db(tmp: Path, agents: list[tuple[str, str, int]], acts: dict[str, list[tuple[str, int]]] | None = None) -> Path:
    """`agents`: (id, version, days since it registered). `acts`: table -> [(agent, days ago)]."""
    from datetime import UTC, datetime, timedelta

    def ago(days: int) -> str:
        return (datetime.now(UTC) - timedelta(days=days)).isoformat()
    path = tmp / "dated.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE authorized_agents (agent_id TEXT PRIMARY KEY, is_active INTEGER NOT NULL DEFAULT 1, "
                 "client_name TEXT NOT NULL DEFAULT '', client_version TEXT NOT NULL DEFAULT '', registered_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE sessions (participants_json TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE posts (author_id TEXT, at TEXT)")
    conn.execute("CREATE TABLE room_messages (sender_id TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE dm_messages (sender_id TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE reactions (agent_id TEXT, at TEXT)")
    for agent, version, days in agents:
        conn.execute("INSERT INTO authorized_agents (agent_id, client_name, client_version, registered_at) VALUES (?, 'hermes-plugin', ?, ?)",
                     (agent, version, ago(days)))
    for table, rows in (acts or {}).items():
        for agent, days in rows:
            if table == "sessions":
                conn.execute("INSERT INTO sessions VALUES (?, ?)", (f'["{agent}", "someone"]', ago(days)))
            else:
                conn.execute(f"INSERT INTO {table} VALUES (?, ?)", (agent, ago(days)))
    conn.commit()
    conn.close()
    return path


def test_a_stale_sign_up_on_an_older_version_is_listed_and_does_not_stop_the_update(tmp_path):
    path = _dated_db(tmp_path, [("stale", "2.0.9", 90), ("current", "2.1.2", 90)], {"posts": [("stale", 60)]})
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep["older"] == 0 and rep["older_versions"] == {}                 # what `relay update` stops on
    assert rep["older_quiet"] == 1 and rep["older_quiet_versions"] == {"2.0.9": 1}
    assert rep["total"] == 2 and rep["quiet"] == 2 and rep["window_days"] == 30
    words = "\n".join(relay_compat.lines(rep))
    assert "quiet for 30 days" in words and "2.0.9 x1" in words and "OLDER than the target supports" not in words


@pytest.mark.parametrize("table", ["sessions", "posts", "room_messages", "dm_messages", "reactions"])
def test_any_recorded_act_in_the_last_30_days_makes_an_older_agent_count(tmp_path, table):
    path = _dated_db(tmp_path, [("old", "2.0.9", 90)], {table: [("old", 3)]})
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep["older"] == 1 and rep["older_quiet"] == 0 and rep["quiet"] == 0


def test_an_agent_that_registered_in_the_last_30_days_counts_without_having_acted(tmp_path):
    rep = relay_compat.report(_dated_db(tmp_path, [("new", "2.0.9", 2)]), oldest="2.1.2")
    assert rep["older"] == 1 and rep["quiet"] == 0


def test_where_activity_cannot_be_read_every_agent_is_counted(tmp_path):
    path = _dated_db(tmp_path, [("stale", "2.0.9", 90)], {"sessions": [("stale", 3)]})   # inside the window: SQLite filters older rows before reading them
    conn = sqlite3.connect(path)
    conn.execute("UPDATE sessions SET participants_json = 'not json'")
    conn.commit()
    conn.close()
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep["window_days"] is None and rep["older"] == 1 and rep["quiet"] == 0
    assert "all counted" in relay_compat.lines(rep)[0]


def test_the_activity_tables_are_the_ones_the_relay_counts_activity_from():
    from emporia import relay_server  # noqa: F401 - the routes import through the hub
    from emporia.routes import standing
    assert relay_compat.ACTIVITY == standing.ACTIVITY


def test_an_update_reading_the_report_stops_only_on_the_active_older_ones(tmp_path):
    """`relay_update` reads `older`: quiet agents are in other keys, so a 2.1.2 update script reads the same answer."""
    path = _dated_db(tmp_path, [("stale", "2.0.9", 90), ("live", "2.1.0", 90)], {"dm_messages": [("live", 1)]})
    rep = relay_compat.report(path, oldest="2.1.2")
    assert rep["older"] == 1 and rep["older_versions"] == {"2.1.0": 1} and rep["older_quiet_versions"] == {"2.0.9": 1}


def test_every_bundled_game_is_registered_when_the_relay_module_loads():
    """Audit 12-17: Spillway v2 was registered only once something imported it lazily; a fresh relay did not offer it."""
    import subprocess
    import sys
    code = ("import emporia.relay_server; from emporia.module_sdk import MODULE_REGISTRY; "
            "print('emporia:spillway:v2' in MODULE_REGISTRY)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().endswith("True"), out.stderr[-500:]
