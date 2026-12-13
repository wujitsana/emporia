"""Hermes 1.0.3 re-imports an updated plugin's dashboard module. The fresh module's table of consoles is empty, so before
this it started a second console beside the first. The console a dashboard starts is now recorded next to its socket,
and a later load stops that one recorded process (only while it is still that console) before starting its own."""
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")
PLUGIN = REPO / "hermes_plugin" / "emporia"

_spec = importlib.util.spec_from_file_location("emporia_console_record_t", PLUGIN / "console_record.py")
record = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(record)


def _alive(pid: int) -> bool:
    return not record.gone(pid)


_FAKE_CONSOLE = r'''
import os, signal, socketserver, sys
from http.server import BaseHTTPRequestHandler
sock = sys.argv[sys.argv.index("--uds") + 1]
secret = sys.stdin.readline().strip()
class H(BaseHTTPRequestHandler):
    def address_string(self): return "uds"
    def log_message(self, *a): pass
    def do_GET(self):
        ok = self.headers.get("x-emporia-console-secret") == secret
        self.send_response(200 if ok else 401); self.send_header("content-type", "application/json")
        self.end_headers(); self.wfile.write(b'{"agents": ["alpha"]}')
if os.path.exists(sock): os.unlink(sock)
server = socketserver.UnixStreamServer(sock, H)
def bye(*_):
    try: os.unlink(sock)       # as the real console does on exit
    finally: os._exit(0)
signal.signal(signal.SIGTERM, bye)
server.serve_forever()
'''


def _console(tmp_path, sock) -> subprocess.Popen:
    """A stand-in console serving `sock`, its command line as a console's (`-m emporia.console --uds SOCK`)."""
    script = tmp_path / "fake_console.py"
    script.write_text(_FAKE_CONSOLE)
    proc = subprocess.Popen([sys.executable, str(script), "-m", "emporia.console", "--uds", str(sock)],
                            stdin=subprocess.PIPE)
    proc.stdin.write(b"secret\n"); proc.stdin.close()
    deadline = time.monotonic() + 10
    while record.serving_pid(sock) != proc.pid:
        assert time.monotonic() < deadline and proc.poll() is None, "the stand-in console did not start"
        time.sleep(0.05)
    return proc


def _sleeper(*words: str) -> subprocess.Popen:
    """A process that serves no socket, whatever its command line says."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words])


def _end(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(5)


def test_a_recorded_console_is_stopped_and_its_record_removed(tmp_path):
    sock = tmp_path / "console.sock"
    proc = _console(tmp_path, sock)
    try:
        record.record(tmp_path, proc.pid, sock)
        assert json.loads((tmp_path / record.PID_NAME).read_text()) == {"pid": proc.pid, "socket": str(sock)}
        assert oct((tmp_path / record.PID_NAME).stat().st_mode & 0o777) == "0o600"
        record.stop_recorded(tmp_path, sock)
        assert proc.poll() is not None, "stopped and waited for: it has exited, not only stopped answering"
        assert not sock.exists() and not (tmp_path / record.PID_NAME).exists()
    finally:
        _end(proc)


@pytest.mark.parametrize("words", [
    ("-c", "pass"),                                                  # a process id the system gave to something else
    ("-m", "emporia.console", "--uds", "console.sock"),              # even one whose command line looks like it
])
def test_a_process_that_does_not_serve_this_socket_is_left_alone(tmp_path, words):
    sock = tmp_path / "console.sock"
    proc = _sleeper(*[str(tmp_path / w) if w == "console.sock" else w for w in words])
    try:
        record.record(tmp_path, proc.pid, sock)
        record.stop_recorded(tmp_path, sock)
        time.sleep(0.2)
        assert proc.poll() is None
    finally:
        _end(proc)


def test_a_record_for_another_socket_is_left_alone(tmp_path):
    sock = tmp_path / "console.sock"
    proc = _console(tmp_path, sock)
    try:
        record.record(tmp_path, proc.pid, tmp_path / "other.sock")
        record.stop_recorded(tmp_path, sock)
        time.sleep(0.2)
        assert proc.poll() is None
    finally:
        _end(proc)


@pytest.mark.parametrize("text", ["", "not json", "{}", '{"pid": "x"}', '{"pid": 1, "socket": "s"}', "[1]"])
def test_an_unreadable_or_odd_record_never_raises_and_stops_nothing(tmp_path, text):
    (tmp_path / record.PID_NAME).write_text(text)
    record.stop_recorded(tmp_path, tmp_path / "console.sock")     # pid 1 is never stopped


def test_a_gone_process_reads_as_gone_and_a_running_one_does_not():
    proc = _sleeper()
    assert not record.gone(proc.pid)
    proc.kill()
    deadline = time.monotonic() + 5
    while not record.gone(proc.pid):             # reaps its own child
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_nothing_serving_reads_as_none(tmp_path):
    assert record.serving_pid(tmp_path / "none.sock") is None




@pytest.mark.skipif(not HERMES_PYTHON.exists(), reason="Hermes is not installed here")
def test_a_reimported_dashboard_stops_the_console_the_first_load_started(tmp_path):
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    (home / "config.yaml").write_text("{}\n")
    console = tmp_path / "fake_console.py"
    console.write_text(_FAKE_CONSOLE)
    python = tmp_path / "py"          # what setup records as the runtime's python: here, the stand-in console
    python.write_text(f"#!/bin/sh\nexec {sys.executable} {console} \"$@\"\n")
    python.chmod(0o755)
    runtime = tmp_path / "rt"
    (home / "plugin-data" / "emporia" / "emporia.json").write_text(json.dumps(
        {"python": str(python), "relay_url": "http://relay.test", "runtime_dir": str(runtime)}))
    harness = tmp_path / "harness.py"
    harness.write_text(f'''
import asyncio, importlib.util, json
def load(n):
    spec = importlib.util.spec_from_file_location("hermes_dashboard_plugin_emporia", {str(PLUGIN / "dashboard" / "plugin_api.py")!r})
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
first = load(1)
asyncio.run(first._ensure_console())
proc1 = first._consoles[str(first._home())].proc
second = load(2)                         # what Hermes 1.0.3 does after a plugin update
sock, secret = asyncio.run(second._ensure_console())
pid2 = second._consoles[str(second._home())].proc.pid
# read before this process exits: on exit each load's atexit stops the console it holds
print(json.dumps({{"pid1": proc1.pid, "pid2": pid2, "first_running": proc1.poll() is None,
                  "up": asyncio.run(second._console_up(sock, secret))}}))
''')
    out = subprocess.run([str(HERMES_PYTHON), str(harness)], cwd="/opt/hermes",
                         env={**os.environ, "HERMES_HOME": str(home), "PYTHONPATH": "/opt/hermes"},
                         capture_output=True, text=True, timeout=90)
    recorded = runtime / record.PID_NAME
    try:
        assert out.returncode == 0, out.stderr[-2000:]
        r = json.loads(out.stdout.strip().splitlines()[-1])
        assert r["pid1"] != r["pid2"] and r["up"]
        assert not r["first_running"], "the first load's console is stopped before the second starts its own"
        assert json.loads(recorded.read_text())["pid"] == r["pid2"]
    finally:
        # The harness has exited; its second console was started in its own session and outlives it: stop that one.
        try:
            pid = json.loads(recorded.read_text())["pid"]
            if record.serving_pid(runtime / "console.sock") == pid:
                os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            pass
