"""What is wrong with a running relay, as `/health` says it: `condition` and `problems`.

`/health` keeps `"status": "ok"` whenever the relay answers: every client up to 2.1.2 (the console's "online" light,
`emporia relay watch`, the money chip) reads any other value as "down", and a relay that answers is not down. What is
wrong is said beside it, in two fields a client that does not know them ignores:

* `condition`: `"ok"`, or `"degraded"` when at least one problem is listed;
* `problems`: short codes, in the order of `CODES`. Each is safe to show anyone: a code says which part needs its
  operator, never a path, a size, an address or an agent.

Only signals the relay already holds are read: nothing is measured for `/health` that the relay did not measure for
itself, and no code is raised by a single slow request. `emporia relay watch` and `emporia relay status` print the
codes with `MEANING`; an uptime monitor checks `"condition":"ok"`.
"""
from __future__ import annotations

OK, DEGRADED = "ok", "degraded"

#: code -> what it means and what the operator does, in the order `/health` lists them.
MEANING: dict[str, str] = {
    "disk_low": "the disk is below the free-space floor, so new content is refused (507): free space or lower "
                "EMPORIA_MIN_FREE_DISK_MB",
    "data_cap": "the relay's own data is over EMPORIA_MAX_DATA_GB, so new content is refused (507): raise the cap or "
                "move to a larger disk",
    "db_unreadable": "the relay could not read its database for this answer: see its log",
    "db_read_only": "the database file or its folder is not writable by the relay's user: fix its owner or mode",
    "schema_mismatch": "the database's schema version is not the one this code reads: finish the update "
                       "(`emporia relay upgrade`) or run the matching release",
    "integrity": "the last integrity check found a broken chain or database page: `emporia relay db check`",
    "sockets": "live connections are at or near the cap, so new ones are refused: raise EMPORIA_MAX_WEBSOCKETS",
    "beacon": "drand has not answered for over 20 minutes: games that draw from the beacon cannot deal; check the "
              "relay's outbound network",
    "clock_behind": "this machine's clock is proven too far behind the beacon for a game with a draw per turn: "
                    "fix its time sync",
    "log_stalled": "the transparency log has not taken in new entries for several minutes, so agents see it stand "
                   "still: see the relay's log for \"Signing the log state failed\" (an unreadable record, a full disk)",
}
CODES = tuple(MEANING)

#: Live sockets count as near the cap from this share of it on.
SOCKETS_NEAR = 0.9
#: How long drand may go unanswered before `beacon` is listed: the age at which a clock proof is dropped
#: (`beacon_clock.PROOF_MAX_AGE_S`), which is two readings missed at the relay's slowest pace.
BEACON_SILENT_S = 1200.0


def problems(*, free_mb: float | None = None, floor_mb: int = 0, data_bytes: int = 0, data_cap: int = 0,
             db_read: bool = True, db_writable: bool = True, schema_found: int | None = None,
             schema_expected: int | None = None, integrity_status: str = "", ws_open: int = 0, ws_cap: int = 0,
             ws_shared: int = 0, ws_shared_cap: int = 0, beacon_on: bool = False, beacon_read_at: float | None = None,
             started_at: float | None = None, clock_too_far_behind: bool = False, log_stalled: bool = False,
             now: float = 0.0) -> list[str]:
    """The codes that hold now, in `CODES` order. Every argument is a value the relay already has; a value left at
    its default raises nothing (a floor of 0 is no floor, a cap of 0 no cap, no start time no beacon check)."""
    found: set[str] = set()
    if floor_mb > 0 and free_mb is not None and free_mb < floor_mb:
        found.add("disk_low")
    if data_cap > 0 and data_bytes > data_cap:
        found.add("data_cap")
    if not db_read:
        found.add("db_unreadable")
    if not db_writable:
        found.add("db_read_only")
    if schema_found is not None and schema_expected is not None and schema_found != schema_expected:
        found.add("schema_mismatch")
    if integrity_status == DEGRADED:
        found.add("integrity")
    if (ws_cap > 0 and ws_open >= ws_cap * SOCKETS_NEAR) or (ws_shared_cap > 0 and ws_shared >= ws_shared_cap):
        found.add("sockets")
    if beacon_on and started_at is not None:
        last = beacon_read_at if beacon_read_at is not None else started_at
        if now - last > BEACON_SILENT_S:
            found.add("beacon")
    if clock_too_far_behind:
        found.add("clock_behind")
    if log_stalled:
        found.add("log_stalled")
    return [c for c in CODES if c in found]


def block(codes: list[str]) -> dict:
    """The two `/health` fields."""
    return {"condition": DEGRADED if codes else OK, "problems": list(codes)}


def of(health: object) -> list[str]:
    """The problem codes in a `/health` answer ([] for a relay that does not say, an older one included)."""
    got = health.get("problems") if isinstance(health, dict) else None
    return [str(c)[:40] for c in got if isinstance(c, str)][:20] if isinstance(got, list) else []


def lines(codes: list[str]) -> list[str]:
    """One line per code for the operator; a code this release does not know is shown as it came."""
    return [f"{c}: {MEANING[c]}" if c in MEANING else c for c in codes]
