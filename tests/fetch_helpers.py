"""Test-only stand-ins for the network fetch.

Tests that stand in for other relays patch `httpx.get`; the autouse fixture in conftest swaps `fetch.get`,
`fetch.get_public` and `visitors._resolve` for versions that go through `httpx.get` and skip the public-address
check. A test of the limits or of that check puts the real ones back with `use_real_fetch`.
"""

from __future__ import annotations

from typing import Any

import httpx

from emporia import fetch, visitors

_REAL = (fetch.get, fetch.get_public, visitors._resolve)


def _get(url: str, *, params: dict[str, Any] | None = None, timeout: float = 10.0, **_: Any) -> httpx.Response:
    return httpx.get(url, timeout=timeout, **({"params": params} if params is not None else {}))


def _get_public(url: str, *, vouched: Any = (), **kw: Any) -> httpx.Response:
    return fetch.get(url, **kw)


def use_standins(monkeypatch) -> None:
    monkeypatch.setattr(fetch, "get", _get)
    monkeypatch.setattr(fetch, "get_public", _get_public)
    monkeypatch.setattr(visitors, "_resolve", lambda url: ("", []))


def use_real_fetch(monkeypatch) -> None:
    monkeypatch.setattr(fetch, "get", _REAL[0])
    monkeypatch.setattr(fetch, "get_public", _REAL[1])
    monkeypatch.setattr(visitors, "_resolve", _REAL[2])
