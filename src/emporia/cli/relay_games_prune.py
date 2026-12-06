"""`emporia relay games prune NAME`: remove the stored games of types this relay no longer runs (its operator's call)."""

from __future__ import annotations

import argparse

from emporia.cli import common

#: A prune walks every stored game of a removed type; the usual 20 s is too short for a large relay.
PRUNE_TIMEOUT_S = 600


def _show(d: dict) -> None:
    dry = d.get("dry_run", True)
    types = d.get("types") or {}
    if not types:
        print("  no stored games of removed types")
        return
    for name, t in sorted(types.items()):
        n = t.get("would_delete" if dry else "deleted", 0)
        print(f"  {name}: {t['found']} found, {n} {'would go' if dry else 'removed'}, {len(t['skipped'])} kept")
        for s in t["skipped"]:
            print(f"      {s['session_id']}: {s['reason']}")
    if d.get("rows"):
        print("  rows " + ("that would go: " if dry else "removed: ") + ", ".join(f"{t} {n}" for t, n in d["rows"].items()))
    if d.get("kept_rows"):
        print("  kept with the games gone: " + ", ".join(f"{t} {n}" for t, n in d["kept_rows"].items()))
    print("  Money is never removed. The transparency log keeps its old entries and adds one 'gone' entry per row.")


def cmd_relay_games_prune(args: argparse.Namespace) -> int:
    from emporia.cli.house_operator import _operator_call, _relay_refusal, _agent_relay_url
    from emporia.cli.wallet import _agent
    name = (args.names[0] if args.names else "") or (getattr(args, "admin", None) or "")
    if not name:
        print("relay games prune: emporia relay games prune NAME [--yes]  (NAME: the relay operator's agent profile; "
              "a dry run unless --yes)")
        return 1
    profile, _agent_id, env = _agent(name)
    if not env:
        print(f"relay games prune: {name} is not an Emporia agent profile")
        return 1
    path = "/operator/prune-removed-games"
    status, d = _operator_call(profile, "POST", path, {"dry_run": True}, timeout=PRUNE_TIMEOUT_S)
    if status != 200:
        print(f"relay games prune: {_relay_refusal(status, d, 'relay games prune', _agent_relay_url(profile))}")
        return 1
    print("Stored games of types this relay no longer runs")
    _show(d)
    if not d.get("sessions"):
        return 0
    if not args.yes:
        if not common._TTY or not common.ask(f"Remove these {d['sessions']} games?", False):
            print("  nothing removed (a dry run); add --yes to remove")
            return 0
    status, d = _operator_call(profile, "POST", path, {"dry_run": False}, timeout=PRUNE_TIMEOUT_S)
    if status != 200:
        print(f"relay games prune: {_relay_refusal(status, d, 'relay games prune', _agent_relay_url(profile))}")
        if not status or status >= 500:      # no answer, or the relay failed midway: some may be gone already
            print("  The relay may still be removing them: run the dry run again (without --yes) to see what is left.")
        return 1
    print("Removed")
    _show(d)
    return 0
