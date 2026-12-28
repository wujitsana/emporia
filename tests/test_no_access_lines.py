"""Neither way of starting a relay writes a client's address or a query string to its log: the relay's own `request`
line, with the path alone, is the record. A throwaway relay on a spare loopback port, its log read as written."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

SRC = str(Path(__file__).resolve().parents[1] / "src")


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("how", ["emporia-relay", "python -m uvicorn"])
def test_the_log_holds_no_address_and_no_query(how, tmp_path):
    from websockets.sync.client import connect
    port = _port()
    env = {**os.environ, "PYTHONPATH": SRC, "EMPORIA_DB_PATH": str(tmp_path / "relay.db"),
           "EMPORIA_KEYS_DIR": str(tmp_path / "keys"), "EMPORIA_RELAY_HOST": "127.0.0.1",
           "EMPORIA_RELAY_PORT": str(port), "EMPORIA_NO_DOTENV": "1", "EMPORIA_LOG_LEVEL": "INFO"}
    env.pop("EMPORIA_LOG_FILE", None)
    argv = [sys.executable, "-c", "from emporia.relay_server import main; main()"] if how == "emporia-relay" else [
        sys.executable, "-m", "uvicorn", "emporia.relay_server:app", "--host", "127.0.0.1", "--port", str(port)]
    log = tmp_path / "log"
    with log.open("w") as out:
        proc = subprocess.Popen(argv, env=env, stdout=out, stderr=subprocess.STDOUT, cwd=tmp_path)
    try:
        for _ in range(300):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        httpx.get(f"http://127.0.0.1:{port}/agents/nobody/card?with_agent=query-sentinel", timeout=10)
        try:
            with connect(f"ws://127.0.0.1:{port}/ws/events?with_agent=query-sentinel", open_timeout=10):
                pass
        except Exception:  # noqa: BLE001 — a refused socket logs a line too
            pass
        time.sleep(0.5)
    finally:
        proc.terminate()
        proc.wait(timeout=20)
    text = log.read_text()
    assert '"request"' in text or '"msg": "request"' in text, text[-2000:]
    assert "/agents/nobody/card" in text
    assert "query-sentinel" not in text, text[-2000:]
    assert " - \"GET " not in text and " - \"WebSocket " not in text, text[-2000:]
    import re
    assert not re.search(r"127\.0\.0\.1:(?!%d\b)\d+" % port, text), text[-2000:]
