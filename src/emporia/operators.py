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

`assign` is the one place that turns rows into operators; every route that needs "the same operator" for many
agents goes through it (or `of_agents` for a database connection).

`operator_of`/`operator_of_row` give one agent's base operator (label or key) with no I/O; `assign` merges
bases by network and reads only the environment settings above.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import secrets
import time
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


def network_of(ip: str | None) -> str:
    """The network an address belongs to for grouping: its IPv4 /24 or IPv6 /56 as text (a /64 is one customer's
    subnet; a /48 is often a whole provider's block, so it would group strangers); "" for a loopback or
    private address, or one that is not an address (a test client, a unix socket)."""
    try:
        addr = ipaddress.ip_address(str(ip or "").strip().split("%")[0])
    except ValueError:
        return ""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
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


def assign(rows: Iterable[Any], now: float | None = None, labels: dict[str, set[str]] | None = None,
           unlinked: Iterable[frozenset[str]] = ()) -> dict[str, str]:
    """{agent_id: operator} for these `authorized_agents` rows: each agent's label or key, merged with every
    label it has ever held (`labels`: {stable_id: labels}, from `held_labels`, so a new label frees nobody) and with
    every agent whose live `network_hash` matches (both registered within `group_days()` of `now`) or that it was
    linked to at registration. `unlinked` is the pairs the relay operator cut (`unlinked_pairs`): those two are
    never merged by a link or a hash. A merged set is named by its smallest member, so the answer does not
    depend on row order."""
    rows = list(rows)
    now = time.time() if now is None else now
    base = {r["agent_id"]: operator_of_row(r) for r in rows}
    parent = {b: b for b in base.values()}
    cut = set(unlinked)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: str, y: str) -> None:
        a, b = find(x), find(y)
        if a != b:
            parent[max(a, b)] = min(a, b)
    for r in rows:      # every label the agent has held is still its operator: a fresh one starts nothing new
        for label in (labels or {}).get(str(_get(r, "stable_id")), ()):
            node = f"label:{label}"
            parent.setdefault(node, node)
            union(base[r["agent_id"]], node)
    if grouping_on():
        # a permanent link: the agent registered alongside another within the window (`network_group` names that
        # agent by stable id, else agent id). Transitive, so A~B and B~C make A, B and C one operator for good.
        by_name = {_name(r): base[r["agent_id"]] for r in rows}
        for r in rows:
            link = _get(r, "network_group")
            if link in by_name and frozenset((_name(r), link)) not in cut:
                union(base[r["agent_id"]], by_name[link])
        cutoff = now - group_days() * 86_400
        seen: dict[str, list[tuple[str, str]]] = {}
        for r in rows:
            h = _get(r, "network_hash")
            at = _ts(_get(r, "registered_at")) if _get(r, "registered_at") else None
            if not h or at is None or at < cutoff:
                continue
            mine = base[r["agent_id"]]
            for other_name, other in seen.setdefault(h, []):
                if frozenset((_name(r), other_name)) not in cut:
                    union(mine, other)
            seen[h].append((_name(r), mine))
    return {agent: find(op) for agent, op in base.items()}


def held_labels(conn: Any, stable: str | None = None) -> dict[str, set[str]]:
    """{stable_id: every operator label the agent has held} from the relay's `operator_log` (its current label is
    not in it unless it was ever declared). The one reader: `assign`, the witness and the blessing all use it."""
    sql, args = "SELECT stable_id, previous, label FROM operator_log", ()
    if stable is not None:
        sql, args = sql + " WHERE stable_id = ?", (stable,)
    out: dict[str, set[str]] = {}
    for r in conn.execute(sql, args):
        out.setdefault(str(r["stable_id"]), set()).update(x for x in (str(r["previous"] or ""), str(r["label"] or "")) if x)
    return out


def unlinked_pairs(conn: Any) -> set[frozenset[str]]:
    """The agent pairs the relay operator cut apart (`network_unlinks`): never grouped by network again."""
    return {frozenset((r["a"], r["b"])) for r in conn.execute("SELECT a, b FROM network_unlinks")}


def unlink(conn: Any, a_id: str, b_id: str, by: str, at: str) -> bool:
    """The relay operator cuts the network link between two agents (by agent id): the link on whichever holds it is
    cleared, both hashes are dropped, and the pair is kept in `network_unlinks` (who, when), so `assign` never
    merges the two by network again. False when the two are not network-linked at all (nothing is written)."""
    rows = {r["agent_id"]: r for r in conn.execute(
        "SELECT agent_id, stable_id, network_hash, network_group FROM authorized_agents WHERE agent_id IN (?, ?)",
        (a_id, b_id))}
    if len(rows) != 2:
        return False
    a, b = rows[a_id], rows[b_id]
    held = [r for r, other in ((a, b), (b, a)) if r["network_group"] and r["network_group"] == _name(other)]
    hashed = bool(a["network_hash"]) and a["network_hash"] == b["network_hash"]
    if not held and not hashed:
        return False
    conn.execute("UPDATE authorized_agents SET network_group = '', network_hash = '' WHERE agent_id IN (?, ?) "
                 "AND (network_group IN (?, ?) OR network_hash != '')", (a_id, b_id, _name(a), _name(b)))
    x, y = sorted((_name(a), _name(b)))
    conn.execute("INSERT OR REPLACE INTO network_unlinks (a, b, removed_by, removed_at) VALUES (?,?,?,?)",
                 (x, y, by, at))
    return True


def shares_an_operator(participants: Iterable[str], who: Any) -> bool:
    """Whether two of these players are one operator, by `who` ({agent: standing with `.operator`}): a game seating
    two of one operator counts for no one (`progression.craft_ratings`)."""
    seated = [p for p in dict.fromkeys(participants) if p]
    return len({(who[p].operator if who and p in who else p) for p in seated}) < len(seated)


#: what the players of a finished game are told when it counted for no one (`shares_an_operator`)
UNCOUNTED_NOTE = ("this game counted for no one's rating: two of its seats were one operator (a shared label or "
                  "network). A counted table seats one agent per operator.")


def history(conn: Any) -> dict[str, Any]:
    """What `assign` reads besides the agents' rows, from a relay database: `assign(rows, **history(conn))`."""
    return {"labels": held_labels(conn), "unlinked": unlinked_pairs(conn)}


def of_agents(conn: Any) -> dict[str, str]:
    """`assign` over every agent of a relay's database."""
    return assign(conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, "
                               "network_group FROM authorized_agents").fetchall(), **history(conn))
