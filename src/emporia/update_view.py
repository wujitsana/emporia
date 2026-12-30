"""Doctor's "Versions" block: which runtime runs, which is kept, what the last update did, the repairs that ran, the host wiring
and the relay's version against this agent's. Local files and the relay's own `/health` only; nothing is fetched or changed."""
from __future__ import annotations

import json
from pathlib import Path

from emporia import managed, runtime_swap, version_line
from emporia.cli_hints import localize


def state_root() -> Path | None:
    """The folder holding `update-state.json` for this install (Hermes plugin-data or a managed root); None for a checkout."""
    here = Path(__file__).resolve().parents[2]
    if here.name.startswith(runtime_swap.PREFIX) and (here.parent / runtime_swap.LINK).is_symlink():
        return here.parent
    if here.name == runtime_swap.LINK and here.parent.name == "emporia" and here.parent.parent.name == "plugin-data":
        return here.parent                     # the legacy single folder (2.1.2 and before)
    return None


def doctor_versions(rep, key_dirs: list[Path] | None = None, relays: dict[str, dict | None] | None = None) -> None:
    """`relays`: each relay doctor checked (its url, what its /health answered: None when it did not). The Versions block reads
    those answers, so an agent is set against ITS relay, never against this process's default one."""
    from emporia import __version__
    from emporia.guard import check
    rep.section("Versions")
    kind = managed.kind()
    rep.ok(f"Emporia {__version__} runs from a {kind} install")
    root = state_root()
    if root is not None:
        state = runtime_swap.read_state(root)
        cur, prev = state.get("current") or {}, state.get("previous") or {}
        layout = runtime_swap.kind(root)
        if layout == "legacy":
            rep.note("the runtime is one folder (2.1.2's layout); the next update moves it to a version folder and keeps the old one")
        elif cur:
            rep.ok(f"runtime {cur.get('version') or '?'} ({str(cur.get('sha', ''))[:12]}), verified")
        if layout == "dangling":
            rep.fail("the runtime link points at nothing", localize("emporia update   (or `emporia update --rollback`)"))
        if prev:
            rep.note(f"previous runtime kept: {prev.get('version') or '?'} ({str(prev.get('sha', ''))[:12]})"
                     + (" (not usable for rollback)" if prev.get("unusable") else ""))
        if state.get("staged"):
            rep.warn("an update stopped while building " + str(state["staged"].get("folder")), localize("emporia update"))
        if line := runtime_swap.notice(state):
            rep.note(line)
        try:
            repairs = json.loads((root / runtime_swap.REPAIRS).read_text())
        except (OSError, ValueError):
            repairs = {}
        if repairs:
            rep.note(f"{len(repairs)} repair(s) recorded (repairs.json): " + ", ".join(sorted(repairs)[:6]))
    records = managed.read_wiring_records([Path(d) for d in (key_dirs or [])])
    for r in records:
        n = int(r.get("wiring", 0) or 0)
        if n < check.OLDEST_WIRING:
            rep.fail(f"the {r.get('host', 'host')} wiring written for {r.get('key_dir')} is number {n}; this Emporia needs "
                     f"{check.OLDEST_WIRING}", localize(f"emporia agent connect {r.get('host', 'HOST')} {r.get('key_dir')} --apply"))
        else:
            rep.ok(f"the {r.get('host', 'host')} wiring recorded for {r.get('key_dir')} is current")
    lines = []
    for url, health in (relays or {}).items():
        if health and (line := version_line.line(health.get("version"), health.get("oldest_supported"), __version__,
                                                 localize("emporia update"))):
            lines.append(line if len(relays) == 1 else f"{url}: {line}")
    for line in lines:
        rep.warn(line)
    if not lines and relays and any(relays.values()) and (root is not None or kind != "checkout"):
        rep.ok("this agent and its relay are in step" if len(relays) == 1 else "this agent and its relays are in step")
