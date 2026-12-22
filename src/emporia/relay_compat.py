"""Who is connected, against what a release still supports: the compat dry run of `emporia relay update`.

A relay stores each agent's declared `client_version` (`authorized_agents`). The release being moved to knows the
oldest Emporia it serves (`compat.OLDEST_SUPPORTED`). This reads the database read-only, groups the active agents
by that declared version and says how many are older than the target supports. Run with the TARGET's code (the
update runs it from the new checkout or image), so the answer is the target's own. Nothing is sent anywhere.

Stdlib only and runnable alone (`python3 relay_compat.py --db PATH --oldest 2.1.2`, or its source passed to `python3 -c`),
so a service relay's update can run it as the service user without depending on the relay's old code.

Only agents active in the last 30 days (`ACTIVE_DAYS`) can stop an update. "Active" is read from the relay's own
records, the same tables its activity count reads (`routes.standing.ACTIVITY`, repeated in `ACTIVITY` here because this
file runs alone): a game the agent sits in that changed, a post, a room message, a DM or a reaction in that time; and an
agent that registered in that time is active too. The relay keeps no sign-in or last-seen time, so an agent that only
read for 30 days counts as quiet. Quiet agents on an older version are listed apart and stop nothing: a sign-up that
never came back must not hold every later update. Where activity cannot be read (a database with no `registered_at`,
an activity table that fails to read), every registered agent is counted, as before, and the words say so.

An agent that never declared a version is listed as unknown, not as older: nothing proves it is behind. So is an agent of
any client other than Emporia's own (`VERSIONED_CLIENTS`): its `client_version` is its host's version (`2.0.31` of a
coding agent, `1.0.4` of Hermes), which says nothing about the Emporia it speaks.

A database that is there and cannot be read is not "no agents": the report says `unread`, the command prints why and exits
non-zero with no machine line, and the update stops (`relay_update`: an unreadable answer stops it).
"""
# ruff: noqa: UP017 - a service relay's update runs this on the host's own python3 (3.9 and newer): `datetime.UTC` is not there
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

MARK = "COMPAT-JSON "          # the line `emporia relay compat` prints for the update to read back
#: Clients whose declared version is the Emporia release itself (`update_note._VERSIONED_CLIENTS`, repeated: this file runs alone).
VERSIONED_CLIENTS = ("hermes-plugin", "sdk")
#: An agent that did nothing here for this many days does not stop an update.
ACTIVE_DAYS = 30
#: (table, the column naming the agent, the column with the time): `routes.standing.ACTIVITY`, repeated (a test compares them).
ACTIVITY = (("sessions", "participants_json", "updated_at"), ("posts", "author_id", "at"),
            ("room_messages", "sender_id", "created_at"), ("dm_messages", "sender_id", "created_at"),
            ("reactions", "agent_id", "at"))
_FROM = "FROM authorized_agents WHERE is_active = 1"


def _rows(conn) -> list[tuple[str, str, str, str | None]]:
    """(agent id, client name, declared version, registered at) of the registered agents that were not removed. A
    database from before the client's name was stored held Emporia's own clients only: each row is read as one. One
    with no `registered_at` gives None there (then nobody can be called quiet)."""
    for cols in ("agent_id, client_name, client_version, registered_at", "agent_id, client_name, client_version, NULL",
                 f"agent_id, '{VERSIONED_CLIENTS[0]}', client_version, registered_at"):
        try:
            return conn.execute(f"SELECT {cols} {_FROM}").fetchall()
        except sqlite3.OperationalError as exc:
            if "no such column" not in str(exc):
                raise
    return conn.execute(f"SELECT agent_id, '{VERSIONED_CLIENTS[0]}', client_version, NULL {_FROM}").fetchall()


def _acted_since(conn, since: str) -> set[str] | None:
    """The agents with a record in an activity table at or after `since` (an ISO time in UTC). A table this database
    does not have yet is skipped; None when one that is there cannot be read (then every agent is counted)."""
    acted: set[str] = set()
    for table, who, at in ACTIVITY:
        if who.endswith("_json"):
            sql = f"SELECT DISTINCT j.value FROM {table}, json_each({table}.{who}) AS j WHERE {table}.{at} >= ?"
        else:
            sql = f"SELECT DISTINCT {who} FROM {table} WHERE {at} >= ?"
        try:
            acted.update(str(r[0]) for r in conn.execute(sql, (since,)) if r[0])
        except sqlite3.Error as exc:
            if "no such table" in str(exc):
                continue
            return None
    return acted


def client_is_older(client_name: str, client_version: str, since: str) -> bool:
    """True only when the client is known to be Emporia's own and older than `since` (another client, or none declared, is
    not called older)."""
    if str(client_name or "").strip().lower() not in VERSIONED_CLIENTS:
        return False
    k, floor = _key(client_version or ""), _key(since)
    return k is not None and floor is not None and k < floor


def _key(version: str) -> tuple[int, ...] | None:
    parts = str(version).strip().lstrip("v").split(".")
    nums = [int(p) for p in (q.split("-")[0].split("+")[0] for q in parts) if p.isdigit()]
    return tuple(nums) if nums else None


def report(db: Path, oldest: str = "", now: datetime | None = None) -> dict:
    """{oldest_supported, total, unknown, older, older_versions, by_version, window_days, quiet, older_quiet,
    older_quiet_versions}; read-only. `total`, `unknown` and `by_version` are of every registered agent. `older` and
    `older_versions` are the ones that stop an update: on an older version AND active in the last `window_days`.
    `quiet` is how many did nothing in that time; the older ones among them are `older_quiet`, listed and never
    stopping. `window_days` is None when activity could not be read: then nobody is quiet. A missing file or table is
    empty (a relay that has registered no one); a database that cannot be read adds `unread` (why), and counts nothing."""
    if not oldest:
        from emporia import compat
        oldest = compat.OLDEST_SUPPORTED
    floor = _key(oldest) or ()
    out: dict = {"oldest_supported": oldest, "total": 0, "unknown": 0, "older": 0, "by_version": {}, "older_versions": {},
                 "window_days": ACTIVE_DAYS, "quiet": 0, "older_quiet": 0, "older_quiet_versions": {}}
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=ACTIVE_DAYS)).isoformat()
    if not Path(db).exists():
        return out
    uri = f"file:{Path(db).as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error as exc:
        return {**out, "unread": str(exc)[:200] or type(exc).__name__}
    try:
        rows = _rows(conn)
        acted = _acted_since(conn, since) if rows and all(r[3] for r in rows) else None
    except sqlite3.Error as exc:
        if "no such table" in str(exc):
            return out
        return {**out, "unread": str(exc)[:200] or type(exc).__name__}
    finally:
        conn.close()
    if acted is None:
        out["window_days"] = None
    for agent, name, version, registered in rows:
        version = (version or "").strip()
        out["total"] += 1
        quiet = acted is not None and str(agent) not in acted and str(registered) < since
        out["quiet"] += quiet
        k = _key(version) if str(name or "").strip().lower() in VERSIONED_CLIENTS else None
        if k is None:
            out["unknown"] += 1
            continue
        out["by_version"][version] = out["by_version"].get(version, 0) + 1
        if k < floor:
            which = "older_quiet" if quiet else "older"
            out[which] += 1
            out[f"{which}_versions"][version] = out[f"{which}_versions"].get(version, 0) + 1
    return out


def lines(rep: dict) -> list[str]:
    """The words of the dry run, for the operator."""
    floor = rep["oldest_supported"]
    if not rep["total"]:
        return [f"   registered agents: none (the target serves Emporia {floor} and later)"]
    low = _key(floor) or ()
    fine = {v: n for v, n in rep["by_version"].items() if (_key(v) or ()) >= low}
    days = rep.get("window_days")
    counted = (f"{rep['total'] - rep.get('quiet', 0)} active in the last {days} days (a game, a post, a message or a "
               f"reaction, or registered in that time)" if days else
               "all counted: when each last acted could not be read from this database")
    out = [f"   {rep['total']} registered agent(s), {counted}; the target serves Emporia {floor} and later"]
    if fine:
        out.append("   supported: " + ", ".join(f"{v} x{n}" for v, n in sorted(fine.items())))
    if rep["unknown"]:
        out.append(f"   no declared Emporia version: {rep['unknown']} (another client, or none declared; not counted as older)")
    if rep["older"]:
        out.append("   OLDER than the target supports: " + ", ".join(
            f"{v} x{n}" for v, n in sorted(rep["older_versions"].items())) +
            "; they lose games and rules that need a newer client, and may be refused new tables")
    if rep.get("older_quiet"):
        out.append(f"   older, and quiet for {days} days (listed only, they do not stop the update): " + ", ".join(
            f"{v} x{n}" for v, n in sorted(rep["older_quiet_versions"].items())) +
            "; one that returns updates first, as any agent on that version would")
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
