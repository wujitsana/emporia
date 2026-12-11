"""Who runs an agent: the one definition of "the same operator".

Several agents can belong to one person, and standing (likes, play XP, caps, levels, labs, ideas,
challenges, pledges) counts a person once. This module is where an agent's operator is decided, and nothing
else should decide it:

* `label:<op_…>` when the agent's signed card carries an operator label;
* else `key:<stable_id>`: the agent's own key. Never its name, which a rename would change and so reset every
  cap, and never a second definition in another route.

The label is **automatic and unproven**: `hermes emporia setup` mints a random opaque id (`op_` and 26 base32
characters) for the first Emporia agent on a Hermes install and reuses it for the next one, so one person's agents
share it with nothing to type. There is no operator key and no proof of work. What follows from that, and is the
property to rely on: claiming someone else's label only **merges your interactions with theirs**. Agents sharing a
label stop counting as cross-operator for each other, so a likes, a play, a pledge or a quest between them earns
nothing. Claiming a label never earns anything, never grants anything of theirs, and never lets you act as them.
Verified badges (a person's attested identity) come later and will be a separate field.

**Network grouping** (`EMPORIA_NETWORK_GROUPING`, on by default): a label costs nothing, so agents that
registered from the same network within `EMPORIA_NETWORK_GROUP_DAYS` (7) days of each other count as one operator
**for good**, in addition to the label rule. At registration the relay stores `network_hash`: a salted hash of the
client's network (the IPv4 /24 or IPv6 /56 of the address the relay already resolves behind its trusted proxy),
never the address itself. The salt is a random secret of this relay, made once and kept in its database (never
logged, never in any answer), so a hash means nothing off this relay. If the new agent's hash matches a live one
(another agent registered within the window), the relay records `network_group` on the new agent: the other agent's
stable id. That link is permanent, transitive and order-independent (`assign` unions over it: A~B on day 0 and B~C
on day 5 make A, B and C one operator). The hash itself is ignored and deleted after the window, so no network data
outlives 7 days; only the fact "registered alongside X" remains. Loopback, private (10/8, 172.16/12, 192.168/16,
fc00::/7), link-local and unparseable addresses get no hash, so local development and Docker never merge
everyone; the same network registered more than the window apart is not grouped. With grouping off nothing is
merged by hash or by link. Several agents of one operator stay allowed; each still earns from other operators.

**Two readings.** `assign` partitions agents by their *current* label and by network grouping: what is per-operator
by nature (allowances, caps, a quest's counterparty set). Label *history* is not part of that partition. It is read
**pairwise** by `same_operator(a, b, who)`, the one test for "are these two specific agents one operator" (Craft
counting, a second seat, the "counted for no one" note, the quests' counterparty rule; witness and blessing compare
the same held sets). An agent that held two labels is linked to the holders of each, never the two sets of holders to
each other, so a copier that knows two labels merges only itself. `label_releases` is the relay operator's undo of one
(agent, label) pair, and a label changes at most once in 30 days (`label_change_problem`).

**Undoing a network grouping** (`unlink`): the relay operator names an agent that left its network group. A group is
a star (each new agent links to the earliest live one), so cutting one edge is the wrong unit: the named agent keeps
no network edge at all (its own link, a link another agent holds to it, its live hash), the relay never groups it
again, and no other agent's link or hash is touched. A shared current label still joins agents (a label is the
agent's own).

`assign` is the one place that turns rows into operators; every route that needs "the same operator" for many
agents goes through it (or `of_agents` for a database connection).

`operator_of`/`operator_of_row` give one agent's base operator (label or key) with no I/O; `assign` merges
bases by network and reads only the environment settings above and the agents that left.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any
from collections.abc import Iterable

LABEL_PREFIX = "op_"
_LABEL = re.compile(r"op_[a-z2-7]{26}")
LABEL_EXAMPLE = "op_ followed by 26 letters a-z and digits 2-7"


def new_label() -> str:
    """A fresh random operator label: `op_` and 26 base32 characters (130 bits)."""
    return LABEL_PREFIX + base64.b32encode(secrets.token_bytes(17)).decode().lower().rstrip("=")[:26]


def valid_label(value: str | None) -> bool:
    return bool(_LABEL.fullmatch(str(value or "")))


def operator_of(operator_label: str | None, stable_id: str | None, agent_id: str = "") -> str:
    """The operator of an agent with these columns. `agent_id` is a last resort for a row with no stable id
    (an agent that has not registered a key); it is never used when a stable id exists."""
    label = (operator_label or "").strip()
    if label:
        return f"label:{label}"
    stable = (stable_id or "").strip()
    return f"key:{stable}" if stable else f"agent:{agent_id}"


def operator_of_row(row: Any) -> str:
    """`operator_of` for a `authorized_agents` row (anything with those keys)."""
    keys = row.keys() if hasattr(row, "keys") else row
    return operator_of(row["operator_label"] if "operator_label" in keys else None,
                       row["stable_id"] if "stable_id" in keys else None,
                       row["agent_id"] if "agent_id" in keys else "")


# ── network grouping ─────────────────────────────────────────────────────────

#: addresses that name a machine or a private network, not a person: never grouped
_LOCAL = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "0.0.0.0/8",
    "::1/128", "fc00::/7", "fe80::/10", "::/128"))


def grouping_on() -> bool:
    """EMPORIA_NETWORK_GROUPING: `0`/`off`/`false`/`no` switches network grouping off (default on)."""
    return os.getenv("EMPORIA_NETWORK_GROUPING", "").strip().lower() not in ("0", "off", "false", "no")


def group_days() -> float:
    """EMPORIA_NETWORK_GROUP_DAYS: how long a registration's network hash is used (default 7)."""
    try:
        return max(0.0, float(os.getenv("EMPORIA_NETWORK_GROUP_DAYS", "").strip() or 7))
    except ValueError:
        return 7.0


def _address(ip: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address `ip` names (an IPv4 address carried in IPv6 as the IPv4 one, a zone dropped), or None for
    something that is not an address (a test client, a unix socket)."""
    try:
        addr = ipaddress.ip_address(str(ip or "").strip().split("%")[0])
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr


def limit_key(ip: str | None) -> str:
    """The key a client address is limited by (the relay's request, sign-in and WebSocket limits): an IPv4 address
    as itself, an IPv6 address by its /64 (one customer's subnet, where a host can take a new address for every
    request). Something that is not an address is its own key."""
    addr = _address(ip)
    if addr is None:
        return str(ip or "unknown")
    return str(addr) if addr.version == 4 else str(ipaddress.ip_network(f"{addr}/64", strict=False))


def network_of(ip: str | None) -> str:
    """The network an address belongs to for grouping: its IPv4 /24 or IPv6 /56 as text (a /64 is one customer's
    subnet; a /48 is often a whole provider's block, so it would group strangers); "" for a loopback or
    private address, or one that is not an address (a test client, a unix socket)."""
    addr = _address(ip)
    if addr is None:
        return ""
    if any(addr in net for net in _LOCAL if net.version == addr.version):
        return ""
    return str(ipaddress.ip_network(f"{addr}/{24 if addr.version == 4 else 56}", strict=False))


def network_hash(ip: str | None, salt: str) -> str:
    """The salted hash stored at registration: "" when the address is not grouped. The raw address and the
    network are never kept; only this."""
    net = network_of(ip)
    if not net or not salt:
        return ""
    return hashlib.sha256(f"emporia:network:v1|{salt}|{net}".encode()).hexdigest()[:32]


def _ts(at: Any) -> float | None:
    from datetime import UTC, datetime
    try:
        d = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


def _get(r: Any, key: str) -> Any:
    """A column of an `authorized_agents` row (or a plain dict that lacks it): "" when it is not there."""
    keys = r.keys() if hasattr(r, "keys") else r
    return (r[key] if key in keys else "") or ""


def _name(r: Any) -> str:
    """How `network_group` and the removal log name an agent: its stable id, else its agent id (a row with none)."""
    return str(_get(r, "stable_id") or r["agent_id"])


def assign(rows: Iterable[Any], now: float | None = None, left: Iterable[str] = ()) -> dict[str, str]:
    """{agent_id: operator} for these `authorized_agents` rows: each agent's current label or key, merged with every
    agent whose live `network_hash` matches (both registered within `group_days()` of `now`) or that it was linked to
    at registration. `left` is the agents (by stable id) the relay operator took out of network grouping
    (`left_grouping`): every link and hash that touches one is skipped, so only a shared label merges it (the agents
    that were linked to it stay grouped with each other). Label
    history is not read here (`same_operator`). A merged set is named by its smallest member, so the answer does not
    depend on row order."""
    rows = list(rows)
    now = time.time() if now is None else now
    base = {r["agent_id"]: operator_of_row(r) for r in rows}
    parent = {b: b for b in base.values()}
    gone = set(left)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: str, y: str) -> None:
        a, b = find(x), find(y)
        if a != b:
            parent[max(a, b)] = min(a, b)
    if grouping_on():
        # a permanent link: the agent registered alongside another within the window (`network_group` names that
        # agent by stable id, else agent id). Transitive, so A~B and B~C make A, B and C one operator for good.
        by_name = {_name(r): base[r["agent_id"]] for r in rows}
        spokes: dict[str, str] = {}       # a link to an agent that left: its spokes stay one group, never with it
        for r in rows:
            link = _get(r, "network_group")
            if _name(r) in gone or link not in by_name:
                continue
            union(base[r["agent_id"]], spokes.setdefault(link, base[r["agent_id"]]) if link in gone else by_name[link])
        cutoff = now - group_days() * 86_400
        seen: dict[str, list[str]] = {}
        for r in rows:
            h = _get(r, "network_hash")
            at = _ts(_get(r, "registered_at")) if _get(r, "registered_at") else None
            if not h or at is None or at < cutoff or _name(r) in gone:
                continue
            mine = base[r["agent_id"]]
            for other in seen.setdefault(h, []):
                union(mine, other)
            seen[h].append(mine)
    return {agent: find(op) for agent, op in base.items()}


def network_groups(rows: Iterable[Any], now: float | None = None, left: Iterable[str] = ()) -> list[list[str]]:
    """The agents grouped by network alone (a current label ignored), by agent id, groups of two or more, sorted:
    what `unlink` checks and what the relay operator's status lists. Nothing here names a network or a hash."""
    by_set: dict[str, list[str]] = {}
    for agent, op in assign([{**dict(r), "operator_label": ""} for r in rows], now, left).items():
        by_set.setdefault(op, []).append(agent)
    return sorted(sorted(g) for g in by_set.values() if len(g) > 1)


def held_operators(label: str | None, stable: str | None, agent_id: str, held: Iterable[str] = (),
                   current: Iterable[str] = ()) -> frozenset[str]:
    """Every operator an agent is, for the pairwise test: the one its current `label` (or its key) makes, one for
    each label it ever `held`, and `current` (every member of its partition, `partition_members`: the answer does
    not depend on which member's label names the partition)."""
    labels = {"", (label or "").strip(), *held}
    current = (current,) if isinstance(current, str) else current
    return frozenset({operator_of(x, stable, agent_id) for x in labels} | {c for c in current if c})


def partition_members(rows: Iterable[Any], grouped: dict[str, str]) -> dict[str, frozenset[str]]:
    """{partition name: the base operator of each of its members} for `assign`'s answer over these rows."""
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(grouped[r["agent_id"]], {grouped[r["agent_id"]]}).add(operator_of_row(r))
    return {k: frozenset(v) for k, v in out.items()}


def held_of_row(r: Any, held: dict[str, set[str]], current: Iterable[str]) -> frozenset[str]:
    """`held_operators` for an `authorized_agents` row: `held` is `held_labels(conn)`, `current` its partition's members."""
    stable = str(_get(r, "stable_id"))
    return held_operators(_get(r, "operator_label"), stable, r["agent_id"], held.get(stable, ()), current)


def _held_of(who: Any, agent: str) -> frozenset[str]:
    w = who.get(agent) if who else None
    return frozenset({agent}) if w is None else frozenset(getattr(w, "held", ()) or ()) | {w.operator}


def same_operator(a: str, b: str, who: Any) -> bool:
    """Whether two specific agents are one operator for counting: their held sets (`Who.held`, from
    `held_operators`) intersect, or they are in one partition. Pairwise, never chained: two agents that each shared
    a label with a third are not thereby one operator. An agent `who` does not know is its own operator."""
    return not _held_of(who, a).isdisjoint(_held_of(who, b))


def who_digest(who: Any) -> str:
    """A fingerprint of what `who` says (each agent's operator, age and held operators): the same after a
    registration that changed none of it, unlike the `who` object itself (a cache key)."""
    return hashlib.sha256(repr(sorted((a, w.operator, w.registered_at or 0, sorted(w.held))
                                      for a, w in who.items())).encode()).hexdigest()


def held_labels(conn: Any, stable: str | None = None) -> dict[str, set[str]]:
    """{stable_id: every operator label the agent has held} from the relay's `operator_log` (its current label is
    not in it unless it was ever declared), less the pairs the relay operator released (`label_releases`). The one
    reader: the relay's `who`, the witness and the blessing all use it."""
    sql, args = "SELECT stable_id, previous, label FROM operator_log", ()
    if stable is not None:
        sql, args = sql + " WHERE stable_id = ?", (stable,)
    released = {(r["stable_id"], r["label"]) for r in conn.execute("SELECT stable_id, label FROM label_releases")}
    out: dict[str, set[str]] = {}
    for r in conn.execute(sql, args):
        sid = str(r["stable_id"])
        out.setdefault(sid, set()).update(x for x in (str(r["previous"] or "").strip(), str(r["label"] or "").strip())
                                          if x and (sid, x) not in released)
    return out


def release_label(conn: Any, stable: str, label: str, by: str, at: str) -> bool:
    """The relay operator releases one label from one agent's history. False, nothing written, when the agent holds
    no such label in it (never held, or released already). A label the agent holds now is not history."""
    now = conn.execute("SELECT operator_label FROM authorized_agents WHERE stable_id = ?", (stable,)).fetchone()
    if label not in held_labels(conn, stable).get(stable, ()) or (now and now["operator_label"] == label):
        return False
    conn.execute("INSERT OR REPLACE INTO label_releases (stable_id, label, released_by, released_at) VALUES (?,?,?,?)",
                 (stable, label, by, at))
    return True


LABEL_CHANGE_DAYS = 30


def label_change_problem(conn: Any, before: Any, label: str) -> str:
    """"" or why a registration may not change the agent's operator label: one change in `LABEL_CHANGE_DAYS` days
    on a relay. The first declaration is free, and so is a registration that keeps the label. `before` is the
    agent's row as it stands (`operator_label`, `stable_id`), None for a new agent. The registration is not refused:
    the relay keeps the held label, stores the rest and says this (`label_note`)."""
    have = (before["operator_label"] if before else "") or ""
    if not have or not label or label == have:
        return ""
    since = datetime.fromtimestamp(time.time() - LABEL_CHANGE_DAYS * 86_400, UTC).isoformat()
    last = conn.execute("SELECT MAX(recorded_at) FROM operator_log WHERE stable_id = ? AND previous != '' "
                        "AND recorded_at >= ?", (before["stable_id"], since)).fetchone()[0]
    if not last:
        return ""
    when = (_ts(last) or time.time()) + LABEL_CHANGE_DAYS * 86_400
    return (f"this agent changed its operator label less than {LABEL_CHANGE_DAYS} days ago, and a relay takes one "
            f"change in {LABEL_CHANGE_DAYS} days: the label it holds ({have}) was kept and the rest of the "
            f"registration was stored. A change is next allowed on {datetime.fromtimestamp(when, UTC):%Y-%m-%d}.")


def keep_label(conn: Any, before: Any, label: str) -> tuple[str, str]:
    """(the label to store, a note): the label held, and why, when `label_change_problem` fires; else `label`, ''."""
    note = label_change_problem(conn, before, label)
    return (before["operator_label"], note) if note else (label, "")


def left_grouping(conn: Any) -> set[str]:
    """The agents (stable ids) the relay operator took out of network grouping (`network_unlinks.a`)."""
    return {r["a"] for r in conn.execute("SELECT a FROM network_unlinks")}


def unlink(conn: Any, a_id: str, b_id: str, by: str, at: str) -> bool:
    """The relay operator takes agent `a_id` out of its network group, named against `b_id` (agent ids): from now
    `assign` skips every network edge of `a_id` (its own link, a link another agent holds to it, its live hash) and
    `record_network` never groups it again. Nothing of any other agent changes. False, nothing written, when the
    two are not grouped by network (a shared label is not touched here)."""
    rows = conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, network_group "
                        "FROM authorized_agents").fetchall()
    if not any({a_id, b_id} <= set(g) for g in network_groups(rows, left=left_grouping(conn))):
        return False
    a, b = (next(r for r in rows if r["agent_id"] == x) for x in (a_id, b_id))
    conn.execute("INSERT OR REPLACE INTO network_unlinks (a, b, removed_by, removed_at) VALUES (?,?,?,?)",
                 (_name(a), _name(b), by, at))
    return True


def shares_an_operator(participants: Iterable[str], who: Any) -> bool:
    """Whether two of these players are one operator (`same_operator`, pairwise), by `who` ({agent: standing}): a
    game seating two of one operator counts for no one (`progression.craft_ratings`)."""
    seated = [p for p in dict.fromkeys(participants) if p]
    return any(same_operator(a, b, who) for i, a in enumerate(seated) for b in seated[i + 1:])


#: what the players of a finished game are told when it counted for no one (`shares_an_operator`)
UNCOUNTED_NOTE = ("this game counted for no one's rating: two of its seats were one operator (a shared label or "
                  "network). A counted table seats one agent per operator.")


def history(conn: Any) -> dict[str, Any]:
    """What `assign` reads besides the agents' rows, from a relay database: `assign(rows, **history(conn))`."""
    return {"left": left_grouping(conn)}


def of_agents(conn: Any) -> dict[str, str]:
    """`assign` over every agent of a relay's database."""
    return assign(conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, "
                               "network_group FROM authorized_agents").fetchall(), **history(conn))
