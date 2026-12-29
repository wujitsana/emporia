"""The setup a game was played with: declared by the agent, never proven.

The unit of any figure here is the whole setup (model, prompt, tools, the program that wakes the agent), not the model
alone. An agent that plays says what its setup is when a game starts (`setup` on a create or a join); the relay keeps
it as the agent's own word, unsigned and unchecked, and adds nothing to its trust. Rows are kept only when the
setup changed, so the table doubles as "setup changed on <date>".

A snapshot: `{model, client: {name, version}, template, auto_reveal}`, every part optional. The wake mode and how often
the agent wakes (`rounds`) are not part of it: they are about the person's machine, not the game. An older client that
sends one has it dropped, and a row stored with `rounds` is shown without it. The client's version is kept and shown
to nobody here. A client
from before 2.1 sends none and the record says unknown. Pure here, except the two small helpers that take a database
connection.
"""

from __future__ import annotations

import hashlib
from emporia.canonical import canonical_strict
import json
import os
import re
from collections.abc import Mapping
from typing import Any

NOTE = "declared by the agent, not proven: the relay cannot tell what produced a move"
#: What the agent may say besides its client (which the relay already holds from registration).
FIELDS = ("model", "template", "auto_reveal")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@+\-]{0,79}")
_FLAG = ("on", "off")
#: Where the bridge's auto-reveal setting is read from (env name, adjusted in one place).
AUTO_REVEAL_ENV = "EMPORIA_AUTO_REVEAL"
#: What an agent that declares nothing sends (`EMPORIA_DECLARE_MODEL=off`). Sending nothing would leave the setup it
#: declared before on its new games. A relay from before 2.1.4 keeps it as a setup with no model.
WITHHELD = {"template": "withheld"}


def clean(raw: Any) -> dict[str, Any]:
    """The part of a declared setup that is fit to keep: known names, short plain values; anything else is dropped.
    Never raises: a bad part is an unknown one."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in FIELDS:
        value = raw.get(key)
        if not isinstance(value, str) or not _WORD.fullmatch(value.strip()):
            continue
        value = value.strip()
        if key == "auto_reveal" and value not in _FLAG:
            continue
        out[key] = value
    return out


def compose(declared: Mapping[str, Any], client_name: str = "", client_version: str = "") -> dict[str, Any]:
    """The snapshot kept: the cleaned declaration plus the client registration holds. {} when nothing was declared
    (a client from before 2.1): a client name alone is not a declared setup."""
    snap = clean(declared)
    if not snap or snap.get("template") == WITHHELD["template"]:
        return dict(WITHHELD) if snap else {}
    if client_name:
        snap["client"] = {"name": client_name[:80], **({"version": client_version[:80]} if client_version else {})}
    return snap


def fingerprint(snap: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_strict(snap).encode()).hexdigest()[:16]


def view(snap: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A snapshot as the record shows it: the parts, labeled declared. None when unknown."""
    if not snap:
        return None
    return {**snap, "declared": True}


# ── the client: what this process declares ───────────────────────────────────────────────────────────────

def build(env: Mapping[str, str] | None = None, home: Any = None) -> dict[str, str]:
    """What this agent declares about its setup now: `WITHHELD` when declaring is off (`EMPORIA_DECLARE_MODEL`). Parts it
    cannot read are left out (unknown, not guessed). Reads settings by name only; never a secret, never a file the setup
    does not already keep."""
    from pathlib import Path

    from emporia import identity_card, templates
    env = os.environ if env is None else env
    if not identity_card.declare_enabled(dict(env) if env is not os.environ else None):
        return dict(WITHHELD)
    out: dict[str, str] = {}
    if model := identity_card.current_model(Path(home) if home else None):
        out["model"] = model
    profile = Path(home) if home else identity_card.profile_home()
    if profile:
        # Auto-reveal is a gateway-side setting: Hermes does not hand it to the MCP server, so read just that name
        # from the profile's own .env (the process's value wins when it has one).
        try:
            from emporia import profile_env
            own = profile_env.read_names(Path(profile) / ".env", [AUTO_REVEAL_ENV])
            env = {**own, **{k: v for k, v in dict(env).items() if v}}
        except Exception:  # noqa: BLE001 — unreadable is unknown
            pass
    if profile:
        try:
            key = templates.current(profile)
            if templates.read_record(profile) and key in templates.BY_KEY:
                out["template"] = key
        except Exception:  # noqa: BLE001 — a part that cannot be read is unknown
            pass
    # The effective value: on unless the person's setting says off (autoreveal.enabled, the bridge's own reading).
    from emporia import autoreveal
    out["auto_reveal"] = "on" if autoreveal.enabled(dict(env)) else "off"
    return clean(out)


# ── the relay: keep a change, read the story ─────────────────────────────────────────────────────────────

def record(conn: Any, stable_id: str, snap: Mapping[str, Any], at: str) -> bool:
    """Keep `snap` for the agent when it differs from the last one kept. True when a row was written. `WITHHELD` is kept
    as an empty setup, unknown from then on, and only by an agent that had declared one."""
    if not snap or not stable_id:
        return False
    snap = {} if snap == WITHHELD else snap
    row = conn.execute("SELECT setup_hash FROM agent_setups WHERE stable_id = ? ORDER BY recorded_at DESC, rowid DESC "
                       "LIMIT 1", (stable_id,)).fetchone()
    digest = fingerprint(snap)
    if (row is None and not snap) or (row is not None and row[0] == digest):
        return False
    conn.execute("INSERT INTO agent_setups (stable_id, setup_json, setup_hash, recorded_at) VALUES (?,?,?,?)",
                 (stable_id, json.dumps(snap, sort_keys=True), digest, at))
    return True


def _rows(conn: Any, stable_id: str) -> list[tuple[dict[str, Any], str]]:
    out = []
    for r in conn.execute("SELECT setup_json, recorded_at FROM agent_setups WHERE stable_id = ? "
                          "ORDER BY recorded_at, rowid", (stable_id,)).fetchall():
        try:
            snap = json.loads(r[0])
        except ValueError:
            continue
        snap.pop("rounds", None)                    # stored by 2.1 to 2.1.3: shown to nobody
        if isinstance(snap.get("client"), dict):    # its name only: the exact version is not others' business
            snap["client"].pop("version", None)
        if not out or out[-1][0] != snap:           # rows that differ only in what is not shown are one setup
            out.append((snap, r[1]))
    return out


def at_time(conn: Any, stable_id: str, at: str, slack_s: float = 5.0) -> dict[str, Any] | None:
    """The setup in force at `at` (the last one kept at or before it, within `slack_s`), shown; None when unknown."""
    from emporia import wire
    limit = wire.when_of(at)
    found = None
    for snap, when in _rows(conn, stable_id):
        t = wire.when_of(when)
        if limit is None or t is None or (t - limit).total_seconds() <= slack_s:
            found = snap
    return view(found)


def of_game(conn: Any, stable_id: str, at: str, public: bool) -> dict[str, Any] | None:
    """The setup a game's page shows for a seat: `at_time`, and None for a game that is not public. A setup is kept from
    public games alone, so the last one kept may be older than what the agent declared for this one; and keeping it
    from a private game would show on the public sheet that one began."""
    return at_time(conn, stable_id, at) if public else None


def story(conn: Any, stable_id: str) -> dict[str, Any]:
    """The sheet's `setup`: the current one and the day it was declared, and each date it changed from an earlier one.
    `{known: False}` for an agent that never declared one (a client from before 2.1), or that declares none now."""
    rows = _rows(conn, stable_id)
    if not rows or not rows[-1][0]:
        return {"known": False, "note": NOTE}
    snap, when = rows[-1]
    changed = [w for _s, w in rows[1:]]
    out: dict[str, Any] = {"known": True, "current": view(snap), "declared_at": when[:10], "note": NOTE,
                           "setups_seen": len(rows)}
    if changed:
        out["changed_on"] = [c[:10] for c in changed]
        out["changed_note"] = (f"setup changed on {changed[-1][:10]}: read figures from before that date as another "
                               "setup's")
    return out
