"""`emporia relay preflight`: the checks a relay update runs on the new code, on a side port, before it serves.
The checks run against a stub HTTP server and a throwaway database; one test starts the real relay on a free port
(never 8088) with every path inside tmp."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from emporia import relay_preflight as pf
from emporia.schema import SCHEMA_VERSION

IDENT = "rid pubkey"


def _serve(routes: dict[str, tuple[int, object]]):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            code, body = routes.get(self.path.split("?")[0], (404, {"detail": "none"}))
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", srv.server_address[1]


def _health(**kw):
    return {"relay_id": "rid", "relay_public_key": "pubkey", "build": "bbbbbbbb", "version": "2.1.3",
            "schema_version": SCHEMA_VERSION, **kw}


def _db(tmp: Path, log: bool = True) -> Path:
    path = tmp / "r.sqlite3"
    conn = sqlite3.connect(path)
    if log:
        conn.execute("CREATE TABLE translog_leaves (idx INTEGER PRIMARY KEY, ref_key INTEGER, record TEXT)")
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    return path


def _run(routes, tmp, expect, ws=lambda *_: True, db=True):
    srv, base, port = _serve(routes)
    try:
        return {n: (ok, d) for n, ok, d in pf.check(base, port, _db(tmp) if db else None, expect,
                                                    schema=SCHEMA_VERSION, ws=ws)}
    finally:
        srv.shutdown()


def test_a_healthy_new_relay_passes_every_check(tmp_path):
    res = _run({"/health": (200, _health()), "/log/state": (404, {"detail": "this relay keeps no transparency log"})},
               tmp_path, pf.Expect(identity=IDENT, build="bbbbbbbb"))
    assert all(ok for ok, _ in res.values()), res
    assert {"health", "identity", "build", "schema", "signed read", "log append", "websocket"} <= set(res)


def test_a_different_identity_fails(tmp_path):
    res = _run({"/health": (200, _health(relay_id="other")), "/log/state": (404, {"detail": "keeps no transparency log"})},
               tmp_path, pf.Expect(identity=IDENT))
    assert not res["identity"][0] and "differs" in res["identity"][1]


def test_a_wrong_build_or_schema_fails(tmp_path):
    res = _run({"/health": (200, _health(build="aaaaaaaa", schema_version=SCHEMA_VERSION - 1)),
                "/log/state": (404, {"detail": "keeps no transparency log"})}, tmp_path, pf.Expect(build="bbbbbbbb"))
    assert not res["build"][0] and not res["schema"][0]


def test_a_relay_that_does_not_answer_fails_at_the_first_check(tmp_path):
    srv, base, port = _serve({})
    try:
        res = pf.check(base, port, None, pf.Expect())
    finally:
        srv.shutdown()
    assert [r[:2] for r in res] == [("health", False)]


def test_a_log_that_lost_entries_or_is_unsigned_fails(tmp_path):
    state = {"type": "x", "size": 3, "root": "ab", "relay_public_key": "pubkey", "signature": "00"}
    res = _run({"/health": (200, _health()), "/log/state": (200, state)}, tmp_path, pf.Expect())
    assert not res["signed read"][0]                      # not a valid signature


def test_a_log_that_is_on_but_shows_nothing_after_entries_before_fails(tmp_path):
    res = _run({"/health": (200, _health()), "/log/state": (404, {"detail": "no log state signed yet"})},
               tmp_path, pf.Expect(log_size=4))
    assert not res["signed read"][0]


def test_a_failed_websocket_fails(tmp_path):
    res = _run({"/health": (200, _health()), "/log/state": (404, {"detail": "keeps no transparency log"})},
               tmp_path, pf.Expect(), ws=lambda *_: False)
    assert not res["websocket"][0]


def test_the_scratch_write_is_rolled_back(tmp_path):
    db = _db(tmp_path)
    assert pf.scratch_write(db) == ""
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM translog_leaves").fetchone()[0] == 0


def test_free_port_is_never_a_relays_own():
    assert pf.free_port() not in (8088, 8089)


def test_the_real_relay_starts_on_a_side_port_passes_and_is_stopped(tmp_path):
    env = tmp_path / ".env"
    data = tmp_path / "data"
    data.mkdir()
    env.write_text(f"EMPORIA_NO_DOTENV=1\nEMPORIA_KEYS_DIR={data}/keys\nEMPORIA_DB_PATH={data}/emporia.sqlite3\n"
                   f"EMPORIA_LOG_DIR={data}/logs\n")
    p = subprocess.run([sys.executable, "-c", "import sys; from emporia.cli import main; sys.exit(main())",
                        "relay", "preflight", "--db", str(data / "emporia.sqlite3"), "--env-file", str(env)],
                       capture_output=True, text=True, timeout=240)
    assert p.returncode == 0, p.stdout + p.stderr
    line = next(ln for ln in p.stdout.splitlines() if ln.startswith(pf.MARK))
    assert json.loads(line[len(pf.MARK):])["ok"] is True


@pytest.mark.parametrize("port", [8088, 8089])
def test_it_refuses_a_relays_own_port(tmp_path, port, capsys):
    assert pf.run(db=tmp_path / "x.sqlite3", expect=pf.Expect(), port=port) == 1
    assert "refusing" in capsys.readouterr().out
