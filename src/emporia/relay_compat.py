"""Who is connected, against what a release still supports: the compat dry run of `emporia relay update`.

A relay stores each agent's declared `client_version` (`authorized_agents`). The release being moved to knows the
oldest Emporia it serves (`compat.OLDEST_SUPPORTED`). This reads the database read-only, groups the active agents
by that declared version and says how many are older than the target supports. Run with the TARGET's code (the
update runs it from the new checkout or image), so the answer is the target's own. Nothing is sent anywhere.

Stdlib only and runnable alone (`python3 relay_compat.py --db PATH --oldest 2.1.2`, or its source passed to `python3 -c`),
so a service relay's update can run it as the service user without depending on the relay's old code.

Every active agent is counted: the relay records no per-agent last-activity time, so there is no 30-day window.

An agent that never declared a version is listed as unknown, not as older: nothing proves it is behind.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

MARK = "COMPAT-JSON "          # the line `emporia relay compat` prints for the update to read back


def _key(version: str) -> tuple[int, ...] | None:
    parts = str(version).strip().lstrip("v").split(".")
    nums = [int(p) for p in (q.split("-")[0].split("+")[0] for q in parts) if p.isdigit()]
    return tuple(nums) if nums else None


def report(db: Path, oldest: str = "") -> dict:
    """{oldest_supported, total, unknown, older, by_version: {version: count}}; read-only, a missing table is empty."""
    if not oldest:
        from emporia import compat
        oldest = compat.OLDEST_SUPPORTED
    floor = _key(oldest) or ()
    out: dict = {"oldest_supported": oldest, "total": 0, "unknown": 0, "older": 0, "by_version": {}, "older_versions": {}}
    uri = f"file:{Path(db).as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error:
        return out
    try:
        rows = conn.execute("SELECT client_version, COUNT(*) FROM authorized_agents WHERE is_active = 1 "
                            "GROUP BY client_version").fetchall()
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    for version, n in rows:
        version = (version or "").strip()
        out["total"] += n
        k = _key(version)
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
        out.append(f"   no declared version: {rep['unknown']} (not counted as older)")
    if rep["older"]:
        out.append("   OLDER than the target supports: " + ", ".join(
            f"{v} x{n}" for v, n in sorted(rep["older_versions"].items())) +
            "; they lose games and rules that need a newer client, and may be refused new tables")
    return out


def cli(db: Path, oldest: str = "") -> int:
    """`emporia relay compat --db PATH`: the words, then one machine line for the update."""
    rep = report(db, oldest)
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
