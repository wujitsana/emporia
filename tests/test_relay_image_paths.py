"""A relay run as its image runs it: the Dockerfile's own settings and nothing else, in a working folder it may not write.

Every test relay names its folders (`tests/conftest.py`, the end-to-end run, the live kits), so nothing noticed when the
move logs' default became a path relative to the working folder: in the image that is the program's own folder, owned by
another user, and the first move of every game would have failed with a 500 (found by reading, 12-22). A relay updated from
2.1.2 would also have shown its older games with no moves.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = Path(".hermes/emporia_audit")


def image_env(data: Path) -> dict[str, str]:
    """The Dockerfile's `ENV` lines with /data at `data`, and no other EMPORIA_ or HERMES_ name."""
    text = re.sub(r"\\\n\s*", " ", (ROOT / "Dockerfile").read_text(encoding="utf-8"))
    env = dict(kv.split("=", 1) for line in re.findall(r"^ENV (.+)$", text, re.M) for kv in line.split() if "=" in kv)
    assert env["HOME"] == "/data" and env["EMPORIA_DB_PATH"].startswith("/data/"), "the image keeps its state in /data"
    env = {k: (str(data) + v.removeprefix("/data") if v.startswith("/data") else v) for k, v in env.items()}
    env.pop("EMPORIA_RUN_AS", None)             # the image's own user: not a user here
    return {**env, "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src"), "EMPORIA_NO_DOTENV": "1"}


@pytest.fixture
def image(tmp_path):
    app, data = tmp_path / "app", tmp_path / "data"
    app.mkdir()
    data.mkdir()
    app.chmod(0o555)
    yield app, data
    app.chmod(0o755)


def run(image, code: str) -> str:
    app, data = image
    r = subprocess.run([sys.executable, "-c", code], cwd=app, env=image_env(data), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    return r.stdout.strip().splitlines()[-1]


LOG = ("from emporia import session_audit as a; a.open_dual_session('sess_new', 'p', 't'); "
       "a.log_private_event('sess_new', 'p', 'move', {}); print(a._AUDIT_BASE.resolve())")


def test_a_new_hosted_relay_keeps_its_move_logs_in_its_data_folder(image):
    data = image[1]
    assert run(image, LOG) == str((data / "audit").resolve())
    assert (data / "audit" / "public" / "sess_new.jsonl").is_file()


def _ran_212(data: Path, session: str, logged: str) -> None:
    public = data / OLD / "public"
    public.mkdir(parents=True)
    (public / f"{logged}.jsonl").write_text(json.dumps({"session_id": logged, "genesis": True, "block_hash": "GENESIS"}) + "\n")
    with sqlite3.connect(data / "emporia.sqlite3") as conn:
        conn.execute("CREATE TABLE sessions (session_id TEXT, created_at TEXT)")
        conn.execute("INSERT INTO sessions VALUES (?, '2026-12-01')", (session,))


def test_a_relay_that_ran_2_1_2_keeps_the_folder_that_holds_its_games(image):
    data = image[1]
    _ran_212(data, "sess_old", "sess_old")
    assert run(image, LOG) == str((data / OLD).resolve())
    assert run(image, "from emporia import session_audit as a; print(len(a.get_public_log('sess_old')) >= 0 "
                      "and (a._PUBLIC_DIR / 'sess_old.jsonl').is_file())") == "True"
    assert not (data / "audit").exists(), "one relay, one folder"


def test_another_relays_logs_in_the_same_home_are_not_taken_for_its_own(image):
    data = image[1]
    _ran_212(data, "sess_mine", "sess_of_another_relay")
    assert run(image, LOG) == str((data / "audit").resolve())


def test_the_relay_module_loads_and_names_no_folder_it_cannot_write(image):
    """The whole relay, imported as the image starts it: every folder it keeps something in is under its data folder."""
    app, data = image
    out = run(image, "import json; from emporia import relay_server as r, session_audit as a, relay_config as c, config; "
                     "print(json.dumps([str(a._AUDIT_BASE), str(r.LOG_DIR), str(c.value('EMPORIA_KEYS_DIR')), str(config.database_path())]))")
    for folder in json.loads(out):
        assert Path(folder).is_absolute() and Path(folder).is_relative_to(data), folder
    assert list(app.iterdir()) == []


def test_a_relay_hosted_inside_a_hermes_profile_keeps_its_2_1_2_games_too(image):
    """2.1.2 wrote to ~/.hermes/emporia_audit whatever profile hosted the relay: the profile's own folder is for new ones."""
    app, data = image
    home = data / ".hermes" / "profiles" / "host"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}\n")
    code = "from emporia import session_audit as a; print(a._AUDIT_BASE.resolve())"

    def at() -> str:
        r = subprocess.run([sys.executable, "-c", code], cwd=app, env={**image_env(data), "HERMES_HOME": str(home)},
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-1500:]
        return r.stdout.strip()
    assert at() == str((home / "plugin-data" / "emporia" / "audit").resolve())
    _ran_212(data, "sess_old", "sess_old")
    assert at() == str((data / OLD).resolve())


def test_a_locked_database_never_moves_the_record_to_a_second_folder(image):
    """An update holds the database for a moment: "cannot be read now" is not "no games of mine there"."""
    from emporia import session_audit
    data = image[1]
    _ran_212(data, "sess_old", "sess_old")
    real = sqlite3.connect

    class Locked:
        def execute(self, *_a):
            raise sqlite3.OperationalError("database is locked")

        def close(self):
            pass
    session_audit.sqlite3.connect = lambda *_a, **_k: Locked()
    try:
        assert session_audit._holds_own_games(data / OLD, data / "emporia.sqlite3") is True
    finally:
        session_audit.sqlite3.connect = real


def test_a_relay_that_cannot_write_its_move_logs_says_so_and_does_not_start(image):
    app, data = image
    code = "from emporia import session_audit as a; print(a.unwritable())"
    assert subprocess.run([sys.executable, "-c", code], cwd=app, env=image_env(data), capture_output=True, text=True).stdout.strip() == ""
    env = {**image_env(data), "EMPORIA_AUDIT_DIR": str(app / "audit")}
    said = subprocess.run([sys.executable, "-c", code], cwd=app, env=env, capture_output=True, text=True).stdout
    assert "cannot be made" in said and str(app / "audit") in said
    start = ("from fastapi.testclient import TestClient\nfrom emporia import relay_server as r\nwith TestClient(r.app): print('started')")
    r = subprocess.run([sys.executable, "-c", start], cwd=app, env=env, capture_output=True, text=True, timeout=180)
    assert "started" not in r.stdout and "EMPORIA_AUDIT_DIR" in r.stdout + r.stderr


def test_the_tools_server_loads_in_a_folder_it_may_not_write_and_leaves_none_behind(image):
    """A host starts the server in `/` or in the person's project: the server made `./.local/logs` at import, for nothing."""
    app, data = image
    env = {"PATH": os.environ["PATH"], "HOME": str(data), "PYTHONPATH": str(ROOT / "src"), "EMPORIA_NO_DOTENV": "1",
           "EMPORIA_KEYS_DIR": str(data / "keys"), "EMPORIA_AGENT_ID": "someone", "EMPORIA_RELAY_URL": "http://127.0.0.1:9",
           "PYTHONDONTWRITEBYTECODE": "1"}
    code = "import emporia.mcp_server; print('loaded')"
    r = subprocess.run([sys.executable, "-c", code], cwd=app, env=env, capture_output=True, text=True, timeout=180)
    assert r.stdout.strip().endswith("loaded"), r.stderr[-1500:]
    open_folder = data / "project"
    open_folder.mkdir()
    subprocess.run([sys.executable, "-c", code], cwd=open_folder, env=env, capture_output=True, text=True, timeout=180, check=True)
    assert list(open_folder.iterdir()) == []


def test_the_update_script_uses_nothing_newer_than_the_python_it_asks_for():
    """It runs on the host's own python3, "3.9 or newer" (`installer/relay-update.sh`): `datetime.UTC` is 3.11's."""
    import ast
    assert "any 3.9 or newer" in (ROOT / "installer" / "relay-update.sh").read_text(encoding="utf-8")
    newer = {"UTC", "StrEnum", "TaskGroup", "ExceptionGroup", "batched", "tomllib", "removeprefixes", "pairwise", "bit_count"}
    for name in ("relay_update.py", "relay_compat.py"):
        tree = ast.parse((ROOT / "src" / "emporia" / name).read_text(encoding="utf-8"), feature_version=(3, 9))
        used = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
        used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not used & newer, (name, used & newer)
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            if getattr(call.func, "id", "") == "dataclass":
                assert not {k.arg for k in call.keywords} & {"slots", "kw_only"}, (name, "dataclass")
            if getattr(call.func, "id", "") == "zip":
                assert "strict" not in {k.arg for k in call.keywords}, (name, "zip")


def test_a_relay_started_with_nothing_set_keeps_its_move_logs_beside_its_database(tmp_path):
    """They went to `.local` in the folder it ran in: a versioned runtime folder, removed by the second update after it, and with it
    the moves of every game (Duet, 12-23)."""
    import subprocess
    import sys
    code = tmp_path / "runtime-1"
    code.mkdir()
    (tmp_path / "home").mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "home"), "EMPORIA_NO_DOTENV": "1", "EMPORIA_ALLOW_ROOT": "1",
           "PYTHONPATH": str(ROOT / "src")}
    done = subprocess.run([sys.executable, "-c", "from emporia import config, session_audit as s; print(config.database_path().parent); "
                           "print(s._AUDIT_BASE)"], env=env, cwd=code, capture_output=True, text=True, timeout=60)
    database, logs = done.stdout.split()
    assert logs == f"{database}/audit" and not logs.startswith(str(code)), done.stdout + done.stderr[-300:]

