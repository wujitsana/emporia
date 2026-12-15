"""`emporia relay preflight`: start the new code on a side port, check it, stop it, before it serves anyone.

The update runs this with the TARGET's code while the real relay is stopped and no agent can reach the new one. It
starts the relay exactly as the service would (same settings, same data) but on 127.0.0.1 and a free port, and checks:

- /health answers with the same `relay_id` and `relay_public_key` as before the update, and the build asked for;
- the schema version is the one this code writes;
- a signed read: the transparency log's latest state (when the relay keeps a log) carries the relay's own signature,
  and the log is not shorter than before the update;
- a log append inside a scratch transaction that is rolled back (the database takes a write);
- a WebSocket accept (the HTTP upgrade of /ws/events answers 101).

Nothing it does is kept: the scratch write is rolled back, the child is stopped. The checks are plain functions of a
base URL so a test can point them at a stub. No network beyond 127.0.0.1.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

MARK = "PREFLIGHT-JSON "


@dataclass
class Expect:
    identity: str = ""         # "relay_id relay_public_key" before the update ("" = not compared)
    build: str = ""            # the short build the new code reports ("" = not compared)
    log_size: int = 0          # the transparency log's size before the update (never shorter after)


def free_port() -> int:
    """A free port on 127.0.0.1, never the relay's own (8088/8089 are skipped even if the OS offers them)."""
    for _ in range(20):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in (8088, 8089):
            return port
    raise OSError("no free port")


def _get(base: str, path: str, timeout: float = 5.0) -> tuple[int, object]:
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None
    try:
        return code, json.loads(raw.decode() or "null")
    except ValueError:
        return code, None


def ws_accepts(host: str, port: int, path: str = "/ws/events", timeout: float = 5.0) -> bool:
    """The HTTP upgrade of a WebSocket answers 101 (hand-made: no package needed)."""
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode()
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.sendall(req)
            return s.recv(64).split(b" ", 2)[1:2] == [b"101"]
    except OSError:
        return False


def scratch_write(db: Path) -> str:
    """"" when the database took a log append inside a transaction that was rolled back, else why not."""
    try:
        conn = sqlite3.connect(str(db), timeout=10, isolation_level=None)
    except sqlite3.Error as e:
        return f"cannot open the database: {e}"
    try:
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE name='translog_leaves'").fetchone()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if has:
                top = conn.execute("SELECT COALESCE(MAX(idx) + 1, 0) FROM translog_leaves").fetchone()[0]
                conn.execute("INSERT INTO translog_leaves (idx, ref_key, record) VALUES (?, 0, '{}')", (top,))
            else:
                conn.execute("CREATE TABLE _preflight_scratch (x)")
        finally:
            conn.execute("ROLLBACK")
        return ""
    except sqlite3.Error as e:
        return f"the database refused a write: {e}"
    finally:
        conn.close()


def check(base: str, port: int, db: Path | None, expect: Expect, *, schema: int | None = None,
          ws: Callable[[str, int], bool] = ws_accepts) -> list[tuple[str, bool, str]]:
    """The checks, each (name, ok, detail). A relay that never answered fails the first one and stops there."""
    out: list[tuple[str, bool, str]] = []
    code, h = _get(base, "/health")
    if code != 200 or not isinstance(h, dict):
        return [("health", False, f"/health did not answer (HTTP {code})")]
    out.append(("health", True, f"version {h.get('version')}, build {h.get('build')}, schema {h.get('schema_version')}"))
    ident = f"{h.get('relay_id')} {h.get('relay_public_key')}"
    if expect.identity:
        out.append(("identity", ident == expect.identity,
                    "the same relay_id and key as before" if ident == expect.identity
                    else f"identity differs: before {expect.identity!r}, now {ident!r}"))
    if expect.build:
        out.append(("build", h.get("build") == expect.build, f"build {h.get('build')} (wanted {expect.build})"))
    if schema is not None:
        out.append(("schema", h.get("schema_version") == schema,
                    f"schema {h.get('schema_version')} (this code writes {schema})"))
    code, state = _get(base, "/log/state")
    detail = str(state.get("detail", "")) if isinstance(state, dict) else ""
    if code == 404 and "no log state signed" in detail:
        out.append(("signed read", not expect.log_size,
                    "the log is on and has signed nothing yet" if not expect.log_size
                    else f"the log had {expect.log_size} entries before and now shows none"))
    elif code == 404:
        out.append(("signed read", True, "the relay keeps no transparency log: nothing to read"))
    else:
        from emporia import logcheck
        key = str(h.get("relay_public_key") or "")
        good = code == 200 and isinstance(state, dict) and logcheck.state_signed(state, [key])
        out.append(("signed read", good, "the log's latest state is signed by this relay" if good
                    else f"the log's state did not verify (HTTP {code})"))
        size = state.get("size") if isinstance(state, dict) else None
        if good and expect.log_size:
            out.append(("log head", isinstance(size, int) and size >= expect.log_size,
                        f"log size {size}, before {expect.log_size}"))
    if db is not None:
        why = scratch_write(db)
        out.append(("log append", not why, why or "a write inside a scratch transaction was taken and rolled back"))
    out.append(("websocket", ws("127.0.0.1", port), "the upgrade of /ws/events answers 101"))
    return out


def _wait_up(base: str, child: subprocess.Popen, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if child.poll() is not None:
            return False
        if _get(base, "/health", 2.0)[0] == 200:
            return True
        time.sleep(0.5)
    return False


def run(*, db: Path, expect: Expect, env_file: Path | None = None, port: int = 0, wait_s: float = 120.0,
        say: Callable[[str], None] = print) -> int:
    """Start the relay on a side port, check it, stop it. 0 when every check passed."""
    from emporia import profile_env
    from emporia.schema import SCHEMA_VERSION
    env = dict(os.environ)
    if env_file is not None:
        env.update(profile_env.read(env_file))
    port = port or free_port()
    if port in (8088, 8089):
        say(f"preflight: refusing port {port}: it is a relay's own port")
        return 1
    env.update(EMPORIA_RELAY_HOST="127.0.0.1", EMPORIA_RELAY_PORT=str(port))
    log = tempfile.TemporaryFile()
    child = subprocess.Popen([sys.executable, "-c", "from emporia.relay_server import main; main()"],
                             env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    results: list[tuple[str, bool, str]] = []
    try:
        if not _wait_up(base, child, wait_s):
            log.seek(0)
            tail = log.read().decode(errors="replace").strip()[-600:]
            results = [("start", False, ("the new relay exited" if child.poll() is not None
                                         else f"the new relay did not answer in {wait_s:.0f}s") + (f": {tail}" if tail else ""))]
        else:
            results = check(base, port, db, expect, schema=SCHEMA_VERSION)
    finally:
        child.terminate()
        try:
            child.wait(15)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(5)
        log.close()
    for name, ok, detail in results:
        say(f"   {'ok  ' if ok else 'FAIL'} {name}: {detail}")
    ok = all(r[1] for r in results)
    say(MARK + json.dumps({"ok": ok, "checks": [[n, o, d] for n, o, d in results]}))
    return 0 if ok else 1


def cli(args) -> int:
    """`emporia relay preflight --db PATH [--env-file F] [--expect-identity "ID KEY"] [--expect-build B8]
    [--expect-log-size N] [--port N]`: run by `emporia relay update` with the target's code; usable by hand."""
    db = Path(args.db).expanduser() if getattr(args, "db", "") else None
    if db is None:
        print("preflight: --db is needed")
        return 1
    return run(db=db, expect=Expect(identity=args.expect_identity, build=args.expect_build,
                                    log_size=int(args.expect_log_size or 0)),
               env_file=Path(args.env_file).expanduser() if args.env_file else None, port=int(args.port or 0))
