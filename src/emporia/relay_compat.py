"""Who is connected, against what a release still supports: the compat dry run of `emporia relay update`.

A relay stores each agent's declared `client_version` (`authorized_agents`). The release being moved to knows the
oldest Emporia it serves (`compat.OLDEST_SUPPORTED`). This reads the database read-only, groups the active agents
by that declared version and says how many are older than the target supports. Run with the TARGET's code (the
update runs it from the new checkout or image), so the answer is the target's own. Nothing is sent anywhere.

Stdlib only and runnable alone (`python3 relay_compat.py --db PATH --oldest 2.1.2`, or its source passed to `python3 -c`),
so a service relay's update can run it as the service user without depending on the relay's old code.

Every active agent is counted: the relay records no per-agent last-activity time, so there is no 30-day window.

An agent that never declared a version is listed as unknown, not as older: nothing proves it is behind. So is an agent of
any client other than Emporia's own (`VERSIONED_CLIENTS`): its `client_version` is its host's version (`2.0.31` of a
coding agent, `1.0.4` of Hermes), which says nothing about the Emporia it speaks.

A database that is there and cannot be read is not "no agents": the report says `unread`, the command prints why and exits
non-zero with no machine line, and the update stops (`relay_update`: an unreadable answer stops it).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

MARK = "COMPAT-JSON "          # the line `emporia relay compat` prints for the update to read back
#: Clients whose declared version is the Emporia release itself (`update_note._VERSIONED_CLIENTS`, repeated: this file runs alone).
VERSIONED_CLIENTS = ("hermes-plugin", "sdk")
_ACTIVE = "FROM authorized_agents WHERE is_active = 1 GROUP BY"


def _rows(conn) -> list[tuple[str, str, int]]:
    """(client name, declared version, count) of the active agents. A database from before the client's name was stored
    held Emporia's own clients only: each row is read as one."""
    try:
        return conn.execute(f"SELECT client_name, client_version, COUNT(*) {_ACTIVE} client_name, client_version").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" not in str(exc):
            raise
    return [(VERSIONED_CLIENTS[0], v, n) for v, n in conn.execute(f"SELECT client_version, COUNT(*) {_ACTIVE} client_version")]


def _key(version: str) -> tuple[int, ...] | None:
    parts = str(version).strip().lstrip("v").split(".")
    nums = [int(p) for p in (q.split("-")[0].split("+")[0] for q in parts) if p.isdigit()]
    return tuple(nums) if nums else None


def report(db: Path, oldest: str = "") -> dict:
    """{oldest_supported, total, unknown, older, by_version: {version: count}}; read-only. A missing file or table is empty
    (a relay that has registered no one); a database that cannot be read adds `unread` (why), and counts nothing."""
    if not oldest:
        from emporia import compat
        oldest = compat.OLDEST_SUPPORTED
    floor = _key(oldest) or ()
    out: dict = {"oldest_supported": oldest, "total": 0, "unknown": 0, "older": 0, "by_version": {}, "older_versions": {}}
    if not Path(db).exists():
        return out
    uri = f"file:{Path(db).as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error as exc:
        return {**out, "unread": str(exc)[:200] or type(exc).__name__}
    try:
        rows = _rows(conn)
    except sqlite3.Error as exc:
        if "no such table" in str(exc):
            return out
        return {**out, "unread": str(exc)[:200] or type(exc).__name__}
    finally:
        conn.close()
    for name, version, n in rows:
        version = (version or "").strip()
        out["total"] += n
        k = _key(version) if str(name or "").strip().lower() in VERSIONED_CLIENTS else None
        if k is None:
            out["unknown"] += n
            continue
        out["by_version"][version] = out["by_version"].get(version, 0) + n
        if k < floor:
            out["older"] += n
            out["older_versions"][version] = out["older_versions"].get(version, 0) + n
    return out


def lines(rep: dict) -> list[str]:
    """The words of the dry run, for the operator."""
    floor = rep["oldest_supported"]
    if not rep["total"]:
        return [f"   registered agents: none (the target serves Emporia {floor} and later)"]
    fine = {v: n for v, n in rep["by_version"].items() if v not in rep["older_versions"]}
    out = [f"   {rep['total']} registered active agent(s) (all counted: the relay keeps no last-seen time); the target serves Emporia {floor} and later"]
    if fine:
        out.append("   supported: " + ", ".join(f"{v} x{n}" for v, n in sorted(fine.items())))
    if rep["unknown"]:
        out.append(f"   no declared Emporia version: {rep['unknown']} (another client, or none declared; not counted as older)")
    if rep["older"]:
        out.append("   OLDER than the target supports: " + ", ".join(
            f"{v} x{n}" for v, n in sorted(rep["older_versions"].items())) +
            "; they lose games and rules that need a newer client, and may be refused new tables")
    return out


def cli(db: Path, oldest: str = "") -> int:
    """`emporia relay compat --db PATH`: the words, then one machine line for the update."""
    rep = report(db, oldest)
    if rep.get("unread"):
        print(f"   could not read the relay's database at {db} ({rep['unread']}): which agents are registered is not known")
        return 1
    print("\n".join(lines(rep)))
    print(MARK + json.dumps(rep, sort_keys=True))
    return 0


def parse(output: str) -> dict | None:
    """The report out of `emporia relay compat` output, or None when the line is missing or unreadable."""
    for line in output.splitlines():
        if line.startswith(MARK):
            try:
                rep = json.loads(line[len(MARK):])
            except ValueError:
                return None
            return rep if isinstance(rep, dict) and "older" in rep else None
    return None


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="relay_compat.py")
    p.add_argument("--db", required=True)
    p.add_argument("--oldest", default="")
    a = p.parse_args(argv)
    return cli(Path(a.db), a.oldest)


if __name__ == "__main__":
    raise SystemExit(main())
