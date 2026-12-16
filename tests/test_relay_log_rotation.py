"""The local relay's log is bounded like Docker's: 10 MB a file, 3 files."""

import argparse
import os
import subprocess
import sys
import types
from pathlib import Path

from emporia import log_rotation as lr
from emporia.cli import relay, relay_host

ROOT = Path(__file__).resolve().parents[1]


def test_one_bound_for_docker_and_the_local_log():
    assert (lr.LOG_MAX_BYTES, lr.LOG_FILES) == (10 * 1024 * 1024, 3)
    src = (ROOT / "src" / "emporia" / "relay_host.py").read_text()
    assert src.count("{DOCKER_MAX_SIZE}") == 2 and src.count("{DOCKER_MAX_FILE}") == 2     # no second spelling of 10m / 3
    assert (lr.DOCKER_MAX_SIZE, lr.DOCKER_MAX_FILE) == ("10m", "3")


def test_a_log_over_the_cap_is_shifted_at_start_and_the_oldest_dropped(tmp_path):
    log = tmp_path / ".relay.log"
    log.write_bytes(b"c" * 50)
    (tmp_path / ".relay.log.1").write_bytes(b"b" * 5)
    (tmp_path / ".relay.log.2").write_bytes(b"a" * 5)
    assert lr.rotate_at_start(log, max_bytes=40) is True
    assert not log.exists()
    assert (tmp_path / ".relay.log.2").read_bytes() == b"b" * 5          # the old .2 is gone
    assert (tmp_path / ".relay.log.1").read_bytes() == b"c" * 40         # an unbounded old log is cut to the cap


def test_a_log_under_the_cap_is_left_alone(tmp_path):
    log = tmp_path / ".relay.log"
    log.write_bytes(b"x" * 10)
    assert lr.rotate_at_start(log, max_bytes=40) is False
    assert lr.rotate_at_start(tmp_path / "none", max_bytes=40) is False
    assert log.read_bytes() == b"x" * 10 and not (tmp_path / ".relay.log.1").exists()


def test_a_running_relay_stream_rolls_over_at_the_cap_and_keeps_three_files(tmp_path):
    log = tmp_path / ".relay.log"
    s = lr.RotatingStream(log, max_bytes=100)
    for i in range(30):
        s.write(f"line {i:02d} " + "." * 12 + "\n")             # 20 bytes a line
    assert log.stat().st_size <= 100
    assert sorted(p.name for p in tmp_path.iterdir()) == [".relay.log", ".relay.log.1", ".relay.log.2"]
    assert "line 29" in log.read_text() and not s.isatty()


def test_a_relay_with_the_env_writes_stdout_and_stderr_through_the_rotating_file(tmp_path):
    log = tmp_path / "r.log"
    code = ("import sys; from emporia import log_rotation as l; assert l.redirect_from_env(); "
            "print('out-line'); sys.stderr.write('err-line\\n')")
    env = {**os.environ, "EMPORIA_RELAY_LOG": str(log), "PYTHONPATH": str(ROOT / "src")}
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert log.read_text() == "out-line\nerr-line\n" and r.stdout == "" and r.stderr == ""
    assert lr.redirect_from_env() is False                          # no env here: nothing replaced


def test_a_crash_before_logging_starts_still_reaches_the_file_the_parent_opened(tmp_path):
    log = tmp_path / ".relay.log"
    env = {**os.environ, "EMPORIA_RELAY_LOG": str(log), "PYTHONPATH": str(ROOT / "src")}
    with open(log, "ab") as out:
        subprocess.run([sys.executable, "-c", "import no_such_module_at_all"], env=env, stdout=out, stderr=out,
                       timeout=60)
    assert "no_such_module_at_all" in log.read_text()


def test_start_rotates_a_big_log_and_hands_the_relay_its_path(tmp_path, monkeypatch):
    log = tmp_path / ".relay.log"
    log.write_bytes(b"x" * (lr.LOG_MAX_BYTES + 1))
    monkeypatch.setattr(relay, "_relay_files", lambda: (tmp_path / "p.pid", log))
    monkeypatch.setattr(relay_host, "this_profile", lambda: None)
    seen = {}

    class Child:
        pid = 999999999

        def __init__(self, argv, env=None, **_kw):
            seen["env"] = env

        def poll(self):
            return None
    monkeypatch.setattr(relay, "subprocess", types.SimpleNamespace(Popen=Child, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(relay, "health", lambda timeout=3.0, url="": {"status": "ok"})
    assert relay._start_relay(say=lambda *_: None) == 0
    assert seen["env"]["EMPORIA_RELAY_LOG"] == str(log)
    assert (tmp_path / ".relay.log.1").stat().st_size == lr.LOG_MAX_BYTES and log.stat().st_size == 0


def test_relay_logs_reads_across_the_files_and_says_older_ones_exist(tmp_path, monkeypatch, capsys):
    log = tmp_path / ".relay.log"
    log.write_text("new1\nnew2\n")
    (tmp_path / ".relay.log.1").write_text("old1\nold2\n")
    monkeypatch.setattr(relay, "_relay_files", lambda: (tmp_path / "p.pid", log))
    assert relay.cmd_relay(argparse.Namespace(action="logs", lines=3)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["old2", "new1", "new2"] and "older logs" in out[3] and ".relay.log.1" in out[3]
    log.unlink()
    (tmp_path / ".relay.log.1").unlink()
    assert relay.cmd_relay(argparse.Namespace(action="logs", lines=3)) == 0
    assert "no log at" in capsys.readouterr().out
