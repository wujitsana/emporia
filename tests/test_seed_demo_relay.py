"""scripts/seed_demo_relay.py fills a fresh relay (it was refused with a 400 at its first register)."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import types
from pathlib import Path

import httpx

from emporia import relay_server as rs

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "seed_demo_relay.py"


def test_the_demo_seed_runs_against_a_fresh_relay(monkeypatch, capsys):
    before = dict(os.environ)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")                # no .env of the machine's is read
    monkeypatch.setenv("EMPORIA_RELAY_URL", "http://testserver")
    spec = importlib.util.spec_from_file_location("seed_demo_relay", SCRIPT)
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    monkeypatch.setitem(sys.modules, "local_relay", types.SimpleNamespace(ensure_relay_running=lambda url: True))
    client = httpx.AsyncClient

    def in_process(*args, **kwargs):
        return client(*args, **{**kwargs, "transport": httpx.ASGITransport(app=rs.app), "base_url": seed.RELAY})

    monkeypatch.setattr(httpx, "AsyncClient", in_process)
    try:
        asyncio.run(seed.seed())
    finally:
        os.environ.clear()
        os.environ.update(before)
    assert '"agents": 5' in capsys.readouterr().out
