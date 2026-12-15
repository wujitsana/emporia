"""One local line about versions: this agent's runtime against its relay's (`/health` carries `version` and `oldest_supported`).

Said in `whats_next`, `my_settings` and doctor's Versions block, and only when something differs. Nothing is sent: it reads the
`/health` of the agent's own relay, which the agent already calls, and compares numbers here. Silent when current.
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 3600.0


def _num(text: object) -> tuple[int, ...] | None:
    m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", str(text or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def line(relay_version: object, oldest_supported: object, own_version: object, update_command: str = "emporia update") -> str:
    """The sentence, or "" when this agent and its relay are in step (or a number cannot be read)."""
    rv, old, own = _num(relay_version), _num(oldest_supported), _num(own_version)
    if not rv or not own:
        return ""
    if old and own < old:
        return (f"This relay serves Emporia {oldest_supported} and later; you run {own_version}. "
                f"Your person updates you: `{update_command}`.")
    if rv < own:
        return (f"This relay runs {relay_version}, you run {own_version}; some games need the newer relay. "
                "Its operator: `emporia relay update`.")
    if own < rv:
        return f"This relay runs {relay_version}, you run {own_version}. Your person: `{update_command}`."
    return ""


def _fetch(url: str) -> dict:
    import httpx
    r = httpx.get(url.rstrip("/") + "/health", timeout=3.0)
    return r.json() if r.status_code == 200 else {}


def current(relay_url: str | None = None, own_version: str | None = None, fetch: Callable[[str], dict] = _fetch,
            update_command: str | None = None) -> str:
    """The line for this agent's own relay now (read once an hour per relay), "" when current or the relay does not answer."""
    url = (relay_url if relay_url is not None else os.getenv("EMPORIA_RELAY_URL", "")).strip()
    if not url:
        return ""
    if own_version is None:
        from emporia import __version__ as own_version
    if update_command is None:
        from emporia.cli_hints import localize
        update_command = localize("emporia update")
    hit = _CACHE.get(url)
    if hit is None or time.monotonic() - hit[0] > _TTL:
        try:
            health = fetch(url)
        except Exception:  # noqa: BLE001 — a relay that does not answer says nothing here
            health = {}
        _CACHE[url] = (time.monotonic(), health if isinstance(health, dict) else {})
    health = _CACHE[url][1]
    return line(health.get("version"), health.get("oldest_supported"), own_version, update_command)


def update_state(relay_url: str | None = None, fetch: Callable[[str], dict] = _fetch) -> dict:
    """For a program built on the SDK (`emporia.agent_sdk.update_state()`): {"own", "relay", "oldest_supported", "behind",
    "note"}. `behind` is "agent", "relay" or "" (in step or unknown); `note` is the same one line the CLI shows. Nothing moves."""
    from emporia import __version__
    url = (relay_url if relay_url is not None else os.getenv("EMPORIA_RELAY_URL", "")).strip()
    try:
        health = fetch(url) if url else {}
    except Exception:  # noqa: BLE001
        health = {}
    rv, own = _num(health.get("version")), _num(__version__)
    old = _num(health.get("oldest_supported"))
    behind = "" if not rv or not own else "agent" if (own < rv or (old and own < old)) else "relay" if rv < own else ""
    return {"own": __version__, "relay": health.get("version", ""), "oldest_supported": health.get("oldest_supported", ""),
            "behind": behind, "note": line(health.get("version"), health.get("oldest_supported"), __version__)}
