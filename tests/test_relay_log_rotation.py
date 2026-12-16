"""The relay's log is bounded, local and Docker alike: 100 MB by default, 4 files of 25 MB (EMPORIA_RELAY_LOG_MB)."""

import argparse
import os
import subprocess
import sys
import types
from pathlib import Path

from emporia import log_rotation as lr
from emporia import relay_host as relay_host_files
from emporia.cli import relay, relay_host

ROOT = Path(__file__).resolve().parents[1]


def test_one_bound_for_docker_and_the_local_log(monkeypatch):
    assert (lr.LOG_MAX_BYTES, lr.LOG_FILES, lr.DEFAULT_TOTAL_MB) == (25 * 1024 * 1024, 4, 100)
    monkeypatch.delenv("EMPORIA_RELAY_LOG_MB", raising=False)
    monkeypatch.delenv("EMPORIA_MAX_DATA_GB", raising=False)
    from emporia.relay_compose import compose_yaml
    assert 'max-size: "25m"' in compose_yaml("./x", False) and 'max-file: "4"' in compose_yaml("./x", False)
    monkeypatch.setenv("EMPORIA_RELAY_LOG_MB", "200")
    assert 'max-size: "50m"' in compose_yaml("./x", False)
    src = (ROOT / "src" / "emporia" / "relay_host.py").read_text()
    assert src.count("{DOCKER_MAX_SIZE}") == 2 and src.count("{DOCKER_MAX_FILE}") == 2     # no second spelling of 10m / 3
    assert (lr.DOCKER_MAX_SIZE, lr.DOCKER_MAX_FILE) == ("10m", "3")           # cloudflared and Caddy keep small caps


def test_the_log_total_is_clamped_between_10_mb_and_5_percent_of_the_data_cap():
    c = lr.clamp_total_mb
    assert c(None) == (100, "") and c("") == (100, "") and c("150") == (150, "")
    assert c("3")[0] == 10 and "outside 10..2048" in c("3")[1]
    assert c("999999")[0] == 2048                                   # 5% of the default 40 GB
    assert c("lots") == (100, "EMPORIA_RELAY_LOG_MB='lots' is not a whole number of MB: using 100")
    assert c("500", "4")[0] == 204                                  # a 4 GB data cap: 5% is 204 MB
    assert c("50", "1")[0] == 50 and c("100", "1")[0] == 51         # 1 GB: 51 MB
    assert c("100", "0")[0] == 100 and c("99999", "0")[0] == 2048    # no data cap: bounded as if 40 GB
    assert c(None, "1")[0] == 51                                     # the default is clamped as well
    assert c("5", "junk")[0] == 10


def test_the_setting_is_a_registered_relay_row_and_sizes_the_files(monkeypatch):
    from emporia import relay_config
    row = relay_config._ROWS["EMPORIA_RELAY_LOG_MB"]
    assert row.default == "100" and row.kind == "int"
    monkeypatch.setenv("EMPORIA_RELAY_LOG_MB", "40")
    monkeypatch.delenv("EMPORIA_MAX_DATA_GB", raising=False)
    assert lr.file_bytes() == 10 * lr.MB
    monkeypatch.setenv("EMPORIA_RELAY_LOG_MB", "1")
    assert lr.file_bytes() == 10 * lr.MB // 4
    assert "docs/environment.md" and "EMPORIA_RELAY_LOG_MB" in (ROOT / "docs" / "environment.md").read_text()


def test_a_bad_setting_is_said_once_in_the_relay_log(tmp_path, monkeypatch):
    log = tmp_path / "r.log"
    monkeypatch.setenv("EMPORIA_RELAY_LOG", str(log))
    monkeypatch.setenv("EMPORIA_RELAY_LOG_MB", "lots")
    saved = (sys.stdout, sys.stderr)
    try:
        assert lr.redirect_from_env() is True
    finally:
        sys.stdout, sys.stderr = saved
    assert log.read_text().count("is not a whole number") == 1


def test_a_log_over_the_cap_is_shifted_at_start_and_the_oldest_dropped(tmp_path):
    log = tmp_path / ".relay.log"
    log.write_bytes(b"c" * 50)
    (tmp_path / ".relay.log.1").write_bytes(b"b" * 5)
    (tmp_path / ".relay.log.2").write_bytes(b"a" * 5)
    (tmp_path / ".relay.log.3").write_bytes(b"z" * 5)
    assert lr.rotate_at_start(log, max_bytes=40) is True
    assert not log.exists()
    assert (tmp_path / ".relay.log.3").read_bytes() == b"a" * 5          # the old .3 is gone
    assert (tmp_path / ".relay.log.2").read_bytes() == b"b" * 5
    assert (tmp_path / ".relay.log.1").read_bytes() == b"c" * 40         # an unbounded old log is cut to the cap


def test_a_log_under_the_cap_is_left_alone(tmp_path):
    log = tmp_path / ".relay.log"
    log.write_bytes(b"x" * 10)
    assert lr.rotate_at_start(log, max_bytes=40) is False
    assert lr.rotate_at_start(tmp_path / "none", max_bytes=40) is False
    assert log.read_bytes() == b"x" * 10 and not (tmp_path / ".relay.log.1").exists()


def test_a_running_relay_stream_rolls_over_at_the_cap_and_keeps_four_files(tmp_path):
    log = tmp_path / ".relay.log"
    s = lr.RotatingStream(log, max_bytes=100)
    for i in range(30):
        s.write(f"line {i:02d} " + "." * 12 + "\n")             # 20 bytes a line
    assert log.stat().st_size <= 100
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".relay.log")) == [".relay.log", ".relay.log.1", ".relay.log.2", ".relay.log.3"]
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
    monkeypatch.delenv("EMPORIA_RELAY_LOG_MB", raising=False)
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


def test_a_docker_relays_log_bound_is_read_from_the_relay_folders_env(tmp_path, monkeypatch):
    monkeypatch.delenv("EMPORIA_RELAY_LOG_MB", raising=False)
    monkeypatch.delenv("EMPORIA_MAX_DATA_GB", raising=False)
    (tmp_path / ".env").write_text("EMPORIA_RELAY_LOG_MB=200\nEMPORIA_SEASON=x\n")
    env = lr.env_for(tmp_path)
    assert env["EMPORIA_RELAY_LOG_MB"] == "200"
    from emporia.relay_compose import compose_yaml
    assert 'max-size: "50m"' in compose_yaml("./x", False, "", env)
    snippet = relay_host_files.snippet_yaml("caddy", "/h", "https://example.invalid/r.git", "a" * 40, "relay.example", env)
    assert 'max-size: "50m", max-file: "4"' in snippet and 'max-size: "10m", max-file: "3"' in snippet   # relay big, small services small
    # the data cap in the same file bounds it: 1 GB is 51 MB
    (tmp_path / ".env").write_text("EMPORIA_RELAY_LOG_MB=200\nEMPORIA_MAX_DATA_GB=1\n")
    assert 'max-size: "12m"' in compose_yaml("./x", False, "", lr.env_for(tmp_path))
    # no .env value: the command's environment, then the default
    (tmp_path / ".env").write_text("")
    monkeypatch.setenv("EMPORIA_RELAY_LOG_MB", "40")
    assert 'max-size: "10m"' in compose_yaml("./x", False, "", lr.env_for(tmp_path))
    monkeypatch.delenv("EMPORIA_RELAY_LOG_MB")
    assert 'max-size: "25m"' in compose_yaml("./x", False, "", lr.env_for(tmp_path))
    # written files go through the same reader
    (tmp_path / ".env").write_text("EMPORIA_RELAY_LOG_MB=80\n")
    relay_host_files.write_into_compose_files(tmp_path, "caddy", "/h", "https://example.invalid/r.git", "a" * 40, "relay.example")
    assert 'max-size: "20m", max-file: "4"' in (tmp_path / relay_host_files.SNIPPET).read_text()
