"""Hermes 1.0.3 re-imports an updated plugin's dashboard module. The fresh module's table of consoles is empty, so before
this it started a second console beside the first. The console a dashboard starts is now recorded next to its socket,
and a later load in the same process stops that console (its own child, serving or still starting) before starting its
own. A process that is not this process's child is never touched."""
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

_FAKE_CONSOLE = r'''
import os, signal, socketserver, sys, time
from http.server import BaseHTTPRequestHandler
sock = sys.argv[sys.argv.index("--uds") + 1]
secret = sys.stdin.readline().strip()
time.sleep(float(os.environ.get("FAKE_CONSOLE_DELAY", "0")))     # a console still starting: not listening yet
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
    try: os.unlink(sock)       # as the real console's server does while it shuts down
    finally: os._exit(0)
signal.signal(signal.SIGTERM, bye)
server.serve_forever()
'''


def _console(tmp_path, sock, delay: float = 0.0) -> subprocess.Popen:
    """A stand-in console for `sock`, a child of this test process; with `delay`, one that has not bound it yet."""
    script = tmp_path / "fake_console.py"
    script.write_text(_FAKE_CONSOLE)
    proc = subprocess.Popen([sys.executable, str(script), "-m", "emporia.console", "--uds", str(sock)],
                            stdin=subprocess.PIPE, env={**os.environ, "FAKE_CONSOLE_DELAY": str(delay)})
    proc.stdin.write(b"secret\n")
    proc.stdin.close()
    if not delay:
        deadline = time.monotonic() + 10
        while not sock.exists():
            assert time.monotonic() < deadline and proc.poll() is None, "the stand-in console did not start"
            time.sleep(0.05)
    return proc


def _end(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(5)


def test_a_recorded_console_is_stopped_waited_for_and_its_record_removed(tmp_path):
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


def test_a_console_still_starting_is_stopped_too(tmp_path):
    """Recorded, not listening yet: before, it was left running and the record dropped; it then bound over the new
    console's socket."""
    sock = tmp_path / "console.sock"
    proc = _console(tmp_path, sock, delay=30)
    try:
        record.record(tmp_path, proc.pid, sock)
        record.stop_recorded(tmp_path, sock)
        assert proc.poll() is not None and not (tmp_path / record.PID_NAME).exists()
    finally:
        _end(proc)


def test_a_process_that_is_not_this_processs_child_is_left_alone_and_so_is_its_record(tmp_path):
    """Another dashboard process's console, or a process id given to something else: not this process's child."""
    sock = tmp_path / "console.sock"
    out = subprocess.run(["sh", "-c", f"{sys.executable} -c 'import time; time.sleep(60)' >/dev/null 2>&1 & echo $!"],
                         capture_output=True, text=True, timeout=10)
    pid = int(out.stdout.strip())                    # a grandchild: its parent shell has exited
    try:
        record.record(tmp_path, pid, sock)
        record.stop_recorded(tmp_path, sock)
        time.sleep(0.2)
        os.kill(pid, 0)                              # still there
        assert (tmp_path / record.PID_NAME).exists()
    finally:
        try:
            os.kill(pid, signal.SIGKILL)             # the one process this test started
        except ProcessLookupError:
            pass


def test_a_record_for_another_socket_is_left_alone(tmp_path):
    sock = tmp_path / "console.sock"
    proc = _console(tmp_path, sock)
    try:
        record.record(tmp_path, proc.pid, tmp_path / "other.sock")
        record.stop_recorded(tmp_path, sock)
        time.sleep(0.2)
        assert proc.poll() is None and (tmp_path / record.PID_NAME).exists()
    finally:
        _end(proc)


def test_a_record_of_a_child_that_already_exited_is_removed(tmp_path):
    sock = tmp_path / "console.sock"
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)    # exited, its exit not yet read
    record.record(tmp_path, proc.pid, sock)
    record.stop_recorded(tmp_path, sock)
    assert not (tmp_path / record.PID_NAME).exists()
    assert proc.poll() == 0                          # its exit was read here; Popen reads it as ended, never raises


@pytest.mark.parametrize("text", ["", "not json", "{}", '{"pid": "x"}', '{"pid": 1, "socket": "s"}', "[1]", "null"])
def test_an_unreadable_or_odd_record_never_raises_and_stops_nothing(tmp_path, text):
    (tmp_path / record.PID_NAME).write_text(text)
    record.stop_recorded(tmp_path, tmp_path / "console.sock")     # pid 1 is never ours


def test_own_child_running_reads_a_child_and_a_stranger():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert record.own_child_running(proc.pid) is True
        assert record.own_child_running(1) is None and record.own_child_running(os.getpid()) is None
    finally:
        _end(proc)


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
print(json.dumps({{"pid1": proc1.pid, "pid2": pid2, "first_running": proc1.poll() is None, "sock": str(sock),
                  "up": asyncio.run(second._console_up(sock, secret))}}))
''')
    started: set[int] = set()        # every console this test made, by the pid it recorded or printed: all stopped at the end
    try:
        out = subprocess.run([str(HERMES_PYTHON), str(harness)], cwd="/opt/hermes",
                             env={**os.environ, "HERMES_HOME": str(home), "PYTHONPATH": "/opt/hermes"},
                             capture_output=True, text=True, timeout=90)
        assert out.returncode == 0, out.stderr[-2000:]
        r = json.loads(out.stdout.strip().splitlines()[-1])
        started.update((r["pid1"], r["pid2"]))
        assert r["pid1"] != r["pid2"] and r["up"]
        assert not r["first_running"], "the first load's console is stopped before the second starts its own"
        # recorded beside the socket: the configured folder, or the short one a deep temp path falls back to
        assert json.loads((Path(r["sock"]).parent / record.PID_NAME).read_text())["pid"] == r["pid2"]
    finally:
        try:
            started.add(int(json.loads((runtime / record.PID_NAME).read_text())["pid"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for pid in started:
            try:        # a console the harness left (it starts them in a session of their own); never a reused pid
                if b"fake_console.py" in Path(f"/proc/{pid}/cmdline").read_bytes():
                    os.kill(pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
