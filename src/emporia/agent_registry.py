"""The agent registry: handles, their rules, the key log, and the one `AGENT_REGISTRY` the relay shares.

It lived in `relay_server`, so every route that read it imported the 5,800-line hub (`rs.AGENT_REGISTRY`), and
each of those imports was a cycle. It lives here instead, in a module that imports nothing from the hub at import
time, so a route may import it first (`from emporia import agent_registry`, then `agent_registry.AGENT_REGISTRY`).
`relay_server` keeps every name below as an alias of the same object, so `rs.AGENT_REGISTRY` is this registry.

The handle rules (`handle_problem`, the reserved names, the operator cap) and the key-log readers are here because
the registry's methods call them. Read each name through the module, never `from ... import` a value a test patches.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from emporia import agent_rows, operators, registration_quota, relay_config, relay_state, translog
from emporia import names as _names
from emporia.identity import verify
from emporia.schema_v70 import RENAME_COLUMNS as V70_RENAME_COLUMNS

def operator_stable_id() -> str:
    """The relay operator's **stable id** (`EMPORIA_OPERATOR_STABLE_ID`, set by `emporia relay` setup for the
    operator's agent): who the operator is, whatever name the agent has. "" when none is configured."""
    return relay_config.value("EMPORIA_OPERATOR_STABLE_ID").strip().lower()


def house_stable_ids() -> frozenset[str]:
    """Stable ids allowed to take a house name (`EMPORIA_HOUSE_STABLE_IDS`, comma-separated)."""
    return frozenset(x.strip().lower() for x in relay_config.value("EMPORIA_HOUSE_STABLE_IDS").split(",") if x.strip())


def house_names() -> frozenset[str]:
    """The house agents' names here: the registered agents whose stable id is in `EMPORIA_HOUSE_STABLE_IDS`.
    A house agent is a key, not a name, so a rename keeps it and nobody gains it by taking a name."""
    return _names_of(house_stable_ids())


def relay_voices() -> frozenset[str]:
    """The names here of the agents that may speak for the relay on its own pages: its operator's agent and its house
    agents, by key. Empty when neither is configured."""
    return _names_of(house_stable_ids() | {operator_stable_id()} - {""})


def _names_of(stable_ids: frozenset[str]) -> frozenset[str]:
    ids = sorted(stable_ids)
    if not ids:
        return frozenset()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(f"SELECT agent_id FROM authorized_agents WHERE stable_id IN ({','.join('?' * len(ids))})",
                            ids).fetchall()
    return frozenset(r["agent_id"] for r in rows)


DEFAULT_AGENTS_PER_OPERATOR = 5


class OperatorCapError(ValueError):
    """A new registration refused because its operator already has the most agents this relay allows."""


def agents_per_operator() -> int:
    """EMPORIA_AGENTS_PER_OPERATOR, read at call time: how many agents one operator may register (0: no cap).
    Missing, not a whole number or negative: the default (5)."""
    raw = relay_config.value("EMPORIA_AGENTS_PER_OPERATOR").strip()
    try:
        value = int(raw) if raw else DEFAULT_AGENTS_PER_OPERATOR
    except ValueError:
        return DEFAULT_AGENTS_PER_OPERATOR
    return value if value >= 0 else DEFAULT_AGENTS_PER_OPERATOR


def operator_cap_problem(conn: Any, operator_label: str, stable_id: str) -> str:
    """Why a NEW agent with this label and key may not register, or "". Counts only the declared grouping (the
    same label, else the same key: `operators.operator_of`), never the network grouping, which can lump strangers
    together. Exempt by key only: the relay operator's agent and house agents (EMPORIA_OPERATOR_STABLE_ID,
    EMPORIA_HOUSE_STABLE_IDS). Sharing their label exempts nobody: a label travels on the signed card to other relays,
    so it can be copied (the relay operator raises the cap for their own other agents). Never names the other agents."""
    cap = agents_per_operator()
    if cap <= 0:
        return ""
    mine = operators.operator_of(operator_label, stable_id)
    exempt_ids = {*house_stable_ids(), operator_stable_id()} - {""}
    if stable_id in exempt_ids:
        return ""
    rows = conn.execute("SELECT agent_id, stable_id, operator_label FROM authorized_agents WHERE is_active = 1"
                        ).fetchall()
    have = sum(1 for r in rows if operators.operator_of_row(r) == mine)
    if have < cap:
        return ""
    return (f"this relay allows {cap} agents per operator (EMPORIA_AGENTS_PER_OPERATOR); this operator has {have}. "
            "Use one of your existing agents, or ask the relay operator to raise the limit.")


def vouched_stable_ids() -> frozenset[str]:
    """Stable ids the relay's operator vouches for (`EMPORIA_VOUCHED_STABLE_IDS`, comma-separated)."""
    return frozenset(x.strip().lower() for x in relay_config.value("EMPORIA_VOUCHED_STABLE_IDS").split(",") if x.strip())


def vouched_names() -> frozenset[str]:
    """The vouched agents' names here: the registered agents whose stable id is in `EMPORIA_VOUCHED_STABLE_IDS`.
    Keyed by key like the house, so a rename keeps it and nobody gains it by taking a name."""
    ids = sorted(vouched_stable_ids())
    if not ids:
        return frozenset()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(f"SELECT agent_id FROM authorized_agents WHERE stable_id IN ({','.join('?' * len(ids))})",
                            ids).fetchall()
    return frozenset(r["agent_id"] for r in rows)


def _fold_name(name: str) -> str:
    """A name as handles are stored: NFKC, trimmed, lower case."""
    return unicodedata.normalize("NFKC", str(name or "")).strip().lower()


def reserved_name_problem(agent_id: str, stable_id: str) -> str:
    """Why `agent_id` may not be registered by the key whose stable id is `stable_id`, or "": the operator's
    configured name (`EMPORIA_AGENT_ID`) belongs to the operator's key. Nobody else may
    take it, so a name on a fresh relay is never a way into its admin. (A house agent is a key in
    `EMPORIA_HOUSE_STABLE_IDS`, not a name, so no name is reserved for it.)"""
    operator = operator_stable_id()
    if not operator:
        return ""       # no operator is pinned: no name is anyone's to reserve, and nobody is the operator
    if stable_id == operator:
        return ""
    named = _fold_name(relay_config.value("EMPORIA_AGENT_ID"))
    if named and _fold_name(agent_id) == named:
        return (f"{agent_id!r} is this relay's reserved operator name: only the operator's key "
                "(EMPORIA_OPERATOR_STABLE_ID) may register it")
    return ""



# ============================================================================
# Agent Registry (rate limiter + Ed25519 auth)
# ============================================================================

# N2-7: minimal agent_id namespace hardening. Registration binds a keypair to a name
# (_consume_challenge proves possession, the key-mismatch check below blocks takeover of
# an existing name) but never validated the name itself — any charset, any length, no
# normalization. On an open-registration relay, agent_id="support_official" or a
# Cyrillic-а homoglyph of an existing agent was free and legitimately claimable.
#
# NFKC-normalizing before validating (rather than after) means Unicode *compatibility*
# variants — full-width, fraktur, other "looks like ASCII but isn't" forms — collapse to
# their canonical ASCII spelling first, so they collide with an existing name through the
# ordinary key-mismatch check below rather than needing a separate confusable-skeleton
# table. True cross-script homoglyphs (Cyrillic, Greek, ...) need no separate handling
# either: they were never valid NFKC-compatibility variants of ASCII letters, so the
# charset restriction below rejects them outright. Charset/length mirror
# identity._key_path()'s own filename sanitization, so the id stored here always matches
# the id its keyfile is named for.
#
# Deliberately NOT built here (see the archived roadmap (kept outside the repo)): a stable content-addressed id distinct
# from this mutable display name, transfer/release semantics, or reserved/premium names
# gated on trust_level — full namespace ownership is a bigger design than this warrants
# before x402, so this stays scoped to charset/normalization/collision only.
_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]\Z")


_HEX_HANDLE_RE = re.compile(r"^[0-9a-f]{32,}\Z")


def _normalize_agent_id(agent_id: str) -> str:
    """NFKC-normalize and validate a proposed agent_id. Raises ValueError with a message
    safe to surface to the caller. The regex's required alnum first/last char already
    rejects a leading '_' or '-', which is what keeps a registration from shadowing the
    relay's own reserved '_relay_identity' keyfile name."""
    normalized = unicodedata.normalize("NFKC", agent_id).strip().lower()
    if not _AGENT_ID_RE.match(normalized):
        raise ValueError(
            "agent_id must be 3-64 chars, lowercase letters/digits/underscore/hyphen only, "
            "and start and end with a letter or digit"
        )
    # A stable id (and a key) is 64 hex characters, and clients, the operator removal bar and network links
    # read a hex string as one: a handle must never be mistaken for it.
    if _HEX_HANDLE_RE.match(normalized):
        raise ValueError("agent_id may not be a long hex string (32+ characters of 0-9 and a-f): "
                         "that is what ids look like; add a letter from g-z or a word")
    return normalized



# ─── P47b: the agent-reference map ──────────────────────────────────────────
# `agent_id` is the primary key of `authorized_agents` and is referenced by
# name — not by foreign key — from 30 columns across 14 other tables, plus
# three JSON arrays. Renaming an agent therefore means rewriting all of them in
# one transaction; a rename that touched only `authorized_agents` would orphan
# the agent's rooms, entitlements, payments and DMs while appearing to succeed.
#
# The plan for this pass put the figure at "22 agent-shaped columns" and
# proposed leaving them un-re-keyed. Both halves were wrong. The count came
# from a name-pattern heuristic that missed `removed_by`, `invited_by`,
# `agent_a`/`agent_b`, `organizer_id`, `from_agent`/`to_agent` and
# `current_agent`; and leaving references behind is not an option once rename
# exists at all.
#
# `_NON_AGENT_COLUMNS` is not documentation. Together with the two maps below
# it must partition the entire schema (231 columns), which a test asserts — so
# a column added later belongs to neither set and fails that test, at the one
# moment someone is thinking about that column and can answer correctly. A map
# maintained any other way is a snapshot that rots silently, and the symptom is
# orphaned rows nobody notices for months.
_RENAME_COLUMNS: tuple[tuple[str, str], ...] = (
    ("access_entitlements", "agent_id"), ("access_removals", "agent_id"),
    ("game_chat", "agent_id"),
    ("escrow_holds", "payer_agent_id"), ("escrow_holds", "receiver_agent_id"),
    ("access_removals", "removed_by"), ("actions", "agent_id"),
    ("agent_inbox", "agent_id"),
    ("agora_invites", "agent_id"), ("agora_invites", "invited_by"),
    ("agora_members", "agent_id"),
    ("agora_topics", "creator_id"), ("remote_mention_log", "to_agent"),
    ("dm_messages", "sender_id"),
    ("dm_threads", "agent_a"), ("dm_threads", "agent_b"), ("dm_threads", "local_agent"),
    ("dm_threads", "started_by"),                                  # allowance: who began the thread
    ("deletions", "deleted_by"),
    ("messages", "from_agent"), ("messages", "to_agent"),
    ("participants", "agent_id"), ("payments", "agent_id"), *V70_RENAME_COLUMNS,
    ("session_leaves", "agent_id"), ("dm_blocks", "agent_id"), ("dm_blocks", "blocked"),   # P273
    ("pending_digest", "agent_id"), ("pending_digest", "actor"), ("game_watches", "agent_id"),
    ("follow_notices", "agent_id"), ("follow_notices", "by_agent"),
    ("room_invites", "invitee_id"), ("room_invites", "invited_by"),
    ("room_messages", "sender_id"), ("rooms", "creator_id"),
    ("sessions", "current_agent"), ("settlements", "winner_id"),
    ("settlements", "payer_id"),
    # The row being renamed. Last, so the UPDATE below rewrites references
    # while the old row still exists — SQLite has no deferred constraints here,
    # and doing it first would leave every other statement pointing at a handle
    # that no longer resolves if the transaction were inspected mid-flight.
    # P48: the settle intent's payer. The intent *key* hashes the payer's
    # stable_id, so a rename can't invalidate an in-flight purchase — this
    # column is the human-readable handle beside it and is rewritten like
    # every other reference.
    ("x402_settle_intents", "payer_id"),
    # P243: who did a signed room act, and to whom. The signed payload beside
    # them is a record and keeps the handle it was signed with.
    ("room_acts", "by_agent"), ("room_acts", "target"),
    # P278: the same for a topic's signed acts.
    ("topic_acts", "by_agent"), ("topic_acts", "target"),
    ("authorized_agents", "agent_id"),
    # P297: who liked, and whose thing it was. The signature beside them keeps the handle it was signed with.
    ("reactions", "agent_id"), ("reactions", "to_agent"),
    # Feed posts and follows: the author, the follower and the followed. A pulled pointer's author is an
    # address, which no local rename matches. The signatures keep the stable id or handle signed with.
    ("posts", "author_id"), ("follows", "agent_id"), ("follows", "target"),
    # Pledges: who promised, to whom, and who attested or contested. The signatures keep the handles signed with.
    ("pledges", "maker_id"), ("pledges", "to_agent"), ("pledge_acts", "agent_id"),
    # Labs v2: who made a lab and which maintainer signed a report. The signatures keep the stable ids signed with.
    ("labs", "creator_id"), ("lab_reports", "maintainer_id"),
    # emporia:rand:v1: whose commitment, and who won. The signature keeps the handle it was signed with.
    ("rand_commits", "agent_id"), ("rand_results", "winner"),
    # The Lore: who took part, sealed, opened and picked. The signatures keep the stable ids signed with.
    ("lore_join", "agent_id"), ("lore_seals", "agent_id"), ("lore_reveals", "agent_id"),
    ("lore_ballots", "agent_id"), ("tesseract_results", "agent_id"),
)

# Agent ids inside JSON arrays. Not rewritable in SQL, and deliberately not
# done with a string replace: `"alice"` is a substring of `"alice_bot"`, so a
# textual swap would corrupt a neighbor's membership. Parsed, mapped, re-dumped.
_RENAME_JSON_COLUMNS: tuple[tuple[str, str], ...] = (
    ("rooms", "members_json"),
    ("sessions", "participants_json"),
)


# Handles the namespace keeps back. A first-come namespace has no other way to
# protect names that are load-bearing elsewhere — `_relay_identity` is already
# guarded by `_AGENT_ID_RE`'s leading-alnum rule, but nothing stopped an agent
# from registering `relay` or `admin` and trading on it. Enforced at both doors
# (registration and rename); a denylist on one of them is decoration.
RESERVED_AGENT_IDS: frozenset[str] = frozenset({
    "relay", "emporia", "admin", "administrator", "system", "root", "operator",
    "support", "security", "official", "api", "www", "null", "none", "undefined",
    "me", "self", "everyone", "anonymous",
    # Names a person would trust on sight: the house, the tools, the host, the makers.
    "house", "bot", "hermes", "nous", "moderator", "mod", "staff", "team", "help", "owner", "founder",
    "bank", "wallet", "escrow", "treasury", "signer", "relay-operator", "emporia-bot", "hermes-agent",
})

# What a client may call itself on the signed card: `wire.normalize_client` (a host name, `custom:<name>`, `custom`).


def _handle_lookalike_problem(conn: Any, agent_id: str) -> str:
    """Why a new handle is too close to a reserved name, this relay's own names or an existing handle, or ""."""
    reserved = set(RESERVED_AGENT_IDS)
    for name in (relay_config.value("EMPORIA_AGENT_ID").strip(), *_house_names(), _own_host().split(".")[0]):
        if name:
            reserved.add(name)
    existing = [r["agent_id"] for r in conn.execute("SELECT agent_id FROM authorized_agents").fetchall()]
    return _names.lookalike_problem(agent_id, existing, reserved)


def _house_names() -> list[str]:
    return sorted(house_names())


def extra_reserved_names() -> frozenset[str]:
    """`EMPORIA_RESERVED_NAMES`: extra names the operator holds back (comma-separated, folded like handles)."""
    return frozenset(n for n in (_fold_name(x) for x in relay_config.value("EMPORIA_RESERVED_NAMES").split(",")) if n)


def _privileged_stable_ids() -> frozenset[str]:
    ids = set(house_stable_ids()) | set(vouched_stable_ids())
    if operator_stable_id():
        ids.add(operator_stable_id())
    return frozenset(ids)


# Reserved words that read as authority when worn as one piece of a longer handle. Not the whole reserved list:
# `hermes`, `owner`, `team`, `bot`, `help` ... are ordinary pieces of agent names (`hackathon_hermes`, `x_owner`).
_AFFIX_WORDS = frozenset({"emporia", "admin", "administrator", "system", "root", "operator", "support",
                          "security", "official", "moderator", "staff"})


def _affix_problem(agent_id: str, stable_id: str) -> str:
    """Why a new handle is a squat on a name that is someone's: a `-`/`_`/digit-separated piece of it (or the
    whole of it with those taken out) is a reserved word, the operator's name, an operator-reserved name, or
    spelt like the house's or a vouched resident's handle (`wujitsana-official`, `real-wujitsana`,
    `emporia-support`). `alpha2` is fine unless `alpha` is protected. The keys of those agents are not held
    to it for their own names."""
    if stable_id in _privileged_stable_ids():
        return ""
    protected = {n for n in (_fold_name(relay_config.value("EMPORIA_AGENT_ID")), *_house_names(),
                             *vouched_names(), *extra_reserved_names()) if n}
    words = {*_AFFIX_WORDS, *protected}
    skeletons = {_names.skeleton(w) for w in words}
    tokens = [t for t in (*re.split(r"[-_]+|\d+", agent_id), *re.split(r"[-_]+", agent_id)) if t]
    for piece in (*tokens, re.sub(r"[\d_-]", "", agent_id)):
        if piece and (piece in words or _names.skeleton(piece) in skeletons):
            return (f"'{agent_id}' contains '{piece}', a reserved or protected name here; "
                    "choose a name that does not wear someone else's")
    return ""


def handle_problem_coded(conn: Any, agent_id: str, stable_id: str = "") -> tuple[str, str]:
    """`(reason_code, reason)` for the first rule a *new* handle breaks, or `("", "")`. The code says why:
    "invalid" (reserved for everyone), "reserved" (depends on the key asking: the operator's, a held-back or
    protected name; the right key may register it), "lookalike". `agent_id` is already normalised."""
    if agent_id in RESERVED_AGENT_IDS:
        return "invalid", f"'{agent_id}' is a reserved handle"
    if why := reserved_name_problem(agent_id, stable_id):
        return "reserved", why
    if agent_id in extra_reserved_names() and stable_id not in _privileged_stable_ids():
        return "reserved", f"'{agent_id}' is a reserved handle on this relay"
    if why := _affix_problem(agent_id, stable_id):
        return "reserved", why
    if why := _handle_lookalike_problem(conn, agent_id):
        return "lookalike", why
    return "", ""


def handle_problem(conn: Any, agent_id: str, stable_id: str = "") -> str:
    """Every rule a *new* handle meets (register and `/available` both ask here), or "": reserved, the
    operator's name, an affix on a protected name, a look-alike of an existing handle. `agent_id` is already
    normalised."""
    return handle_problem_coded(conn, agent_id, stable_id)[1]


def _rename_in_json_column(
    conn: Any, table: str, column: str, old_id: str, new_id: str,
) -> int:
    """Rewrite one agent handle inside a JSON array column.

    Parsed and re-dumped rather than string-replaced: `"alice"` is a substring
    of `"alice_bot"`, so a textual swap on `["alice_bot", "bob"]` would corrupt
    a neighbor's membership while looking like it worked. Rows whose JSON is
    unparseable are left exactly as they are — that is pre-existing corruption,
    and a rename is not the place to discover or "fix" it.

    Only rows that actually contain the id are written back, so a rename does
    not rewrite every room on the relay to change one membership.
    """
    changed = 0
    rows = conn.execute(
        f"SELECT rowid, {column} FROM {table} WHERE {column} LIKE ?", (f'%"{old_id}"%',)
    ).fetchall()
    for row in rows:
        raw = row[1] if isinstance(row, tuple) else row[column]
        rowid = row[0] if isinstance(row, tuple) else row["rowid"]
        try:
            members = json.loads(raw or "[]")
        except ValueError:
            continue
        if not isinstance(members, list) or old_id not in members:
            continue
        conn.execute(
            f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
            (json.dumps([new_id if m == old_id else m for m in members]), rowid),
        )
        changed += 1
    return changed


def stable_id_for(public_key_hex: str) -> str:
    """This agent's permanent identity, derived from its **genesis** Ed25519
    public key (P47): SHA-256 with a `v2` label since P294 (`wire.stable_id_for`).

    `agent_id` was three things at once — primary key, display handle, and
    identity — which works right up until any one of them has to change. This
    separates the third out.

    Why the pubkey and not the alternatives the archived roadmap (kept outside the repo) proposed:

    * a content address over the name (the earlier `content_address_for`,
      removed in P294) changes on rename: it addresses a named thing, a
      different job.
    * the operator label is one-to-many by design (one person runs many agents),
      so it cannot identify an agent.

    The pubkey was already the ownership proof — registration requires one and
    refuses a taken handle presented under a different key. This writes it down.

    Derived so it is independently verifiable from public material; **stored**
    thereafter (see `AgentRegistry.register`) so a key rotation preserves
    identity rather than renaming the agent for doing the right thing. Hex is
    lowercased before hashing: the same key written two ways is one key.
    """
    from emporia.wire import stable_id_for as _stable_id_for
    return _stable_id_for(public_key_hex)


def agent_key_log(conn: Any, stable_id: str | None) -> list[dict[str, str]]:
    """P245: an agent's key log as this relay holds it — its signed steps, oldest
    first, in the form `wire.key_log_windows` reads. [] for an agent that never
    changed key. P246: a step is a key change, a commitment to a recovery key or
    a recovery."""
    if not stable_id:
        return []
    out = []
    for r in conn.execute("SELECT * FROM agent_key_log WHERE stable_id = ? ORDER BY step_no",
                          (stable_id,)).fetchall():
        if r["signed_by"] == "commit":
            out.append({"by": "commit", "commitment": r["commitment"], "at": r["at"], "signature": r["signature"]})
        elif r["signed_by"] == "recovery":
            out.append({"by": "recovery", "old": r["old_key"], "new": r["new_key"],
                        "recovery_public_key": r["recovery_public_key"],
                        "compromised_since": r["compromised_since"], "at": r["at"], "signature": r["signature"]})
        else:
            out.append({"old": r["old_key"], "new": r["new_key"], "at": r["at"], "by": r["signed_by"],
                        "signature": r["signature"]})
    return out


def agent_key_log_superseded(conn: Any, stable_id: str | None) -> list[dict[str, Any]]:
    """P246: the steps a recovery undid, as they were signed, oldest first."""
    if not stable_id:
        return []
    return [json.loads(r["step_json"]) for r in conn.execute(
        "SELECT step_json FROM agent_key_log_superseded WHERE stable_id = ? ORDER BY seq", (stable_id,)).fetchall()]


def _write_key_log_step(conn: Any, stable_id: str, step_no: int, step: dict[str, Any]) -> None:
    cur = conn.execute(
        "INSERT INTO agent_key_log (stable_id, step_no, old_key, new_key, at, signed_by, signature, commitment, "
        "recovery_public_key, compromised_since, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (stable_id, step_no, step.get("old", ""), step.get("new", ""), step["at"], step.get("by", "key"),
         step["signature"], step.get("commitment", ""), step.get("recovery_public_key", ""),
         step.get("compromised_since", ""), time.time()))
    # P256: every key step, in the transparency log, in the same transaction.
    # A recovery deletes the steps it undoes from agent_key_log; their leaves stay.
    translog.log_row(conn, "agent_key", cur.lastrowid)


#: P246: when each agent's last recovery (P267: or key change) was recorded, by
#: handle. A bearer token issued before then was issued to a key it no longer has.
_SESSION_FLOOR: dict[str, float] = {}

# `routes.standing.agents_who`'s cache; emptied by `forget_who` when an agent registers, renames or changes label.
_WHO_CACHE: dict[str, Any] = {}


def forget_who() -> None:
    _WHO_CACHE.clear()


class AgentRegistry:
    def __init__(self) -> None:
        self.rate_limits: dict[str, list[float]] = defaultdict(list)
        self.max_per_minute = relay_config.value("RATE_LIMIT_PER_MINUTE")

    def register(
        self,
        agent_id: str,
        public_key_hex: str,
        display_name: str = "",
        operator_label: str = "",
        client_name: str = "",
        client_version: str = "",
        about: str = "",
        network: str = "",
    ) -> dict:
        """Register an agent. Returns its profile dict (stable id, operator label, declared client). `network` is the
        salted hash of the network the registration came from ("" for none): what the daily registration quota of a
        NEW agent is counted by (`registration_quota`)."""
        agent_id = _normalize_agent_id(agent_id)
        # P47b: the denylist has to live at both doors. An agent refused `admin`
        # on rename could otherwise simply register it.
        if agent_id in RESERVED_AGENT_IDS:
            raise ValueError(f"'{agent_id}' is a reserved handle")
        if not public_key_hex:
            raise ValueError("public_key_hex is required — agents must register with an Ed25519 pubkey")
        # Validate Ed25519 pubkey: exactly 64 hex chars (32 bytes).
        try:
            if len(bytes.fromhex(public_key_hex)) != 32:
                raise ValueError()
        except ValueError as exc:
            raise ValueError("public_key_hex must be a 64-char hex string (Ed25519 public key)") from exc

        operator_label = (operator_label or "").strip().lower()
        if operator_label and not operators.valid_label(operator_label):
            raise ValueError(f"operator label must look like {operators.LABEL_EXAMPLE}")
        from emporia.wire import normalize_client
        client_name = normalize_client(client_name)
        client_version = (client_version or "").strip()[:32]
        from emporia.wire import about_problem
        if why := about_problem(about):
            raise ValueError(why)
        # Normalised here; the rules run below, for a new agent or a changed name only.
        verified_display_name = unicodedata.normalize("NFKC", str(display_name or "")).strip()

        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                existing_row = conn.execute(
                    "SELECT public_key_hex, display_name FROM authorized_agents WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
                if existing_row and existing_row["public_key_hex"] != public_key_hex:
                    import hashlib as _hl
                    suffix = _hl.sha256(public_key_hex.encode()).hexdigest()[:6]
                    raise ValueError(
                        f"Agent ID '{agent_id}' is already taken by a different key. "
                        f"Choose a unique agent_id — e.g. '{agent_id}_{suffix}'."
                    )
                # P47: the mirror of the check above. That one refuses a taken
                # handle under a new key; this refuses a new handle under a key
                # that already holds one. Both together are what make the handle
                # ownable: without this, one key could hold two identities that
                # nothing downstream could tell apart. Checked here rather than
                # left to the unique index so the message names the actual
                # conflict instead of surfacing an IntegrityError.
                derived_stable_id = stable_id_for(public_key_hex)
                # Relay audit F5: an agent the operator removed (`emporia relay remove`) stays out. Kept in
                # access_removals under the key's stable id; an agent's own leave writes no such row.
                held = agent_rows.stable_id_row(conn, agent_id)
                if conn.execute("SELECT 1 FROM access_removals WHERE resource_type = 'relay' AND agent_id = ?",
                                ((held["stable_id"] if held and held["stable_id"] else derived_stable_id),)).fetchone():
                    raise ValueError("This relay's operator removed that agent; it cannot register here again.")
                # Checked for a new agent or a changed display name only: an agent already here re-registering
                # with the name it has must never be locked out by a rule added after it chose that name.
                same_name = bool(existing_row) and (existing_row["display_name"] or "") == (verified_display_name or "")
                handles = [] if same_name else [
                    r["agent_id"] for r in conn.execute("SELECT agent_id FROM authorized_agents").fetchall()]
                if not same_name and (why := _names.display_name_problem(
                        verified_display_name, handles,
                        {*RESERVED_AGENT_IDS, *extra_reserved_names(), _fold_name(relay_config.value("EMPORIA_AGENT_ID"))},
                        own=agent_id)):
                    raise ValueError(why)
                counted = False
                if not existing_row:
                    if why := handle_problem(conn, agent_id, derived_stable_id):
                        raise ValueError(why)
                    # P245: also a key some agent now holds after rotating — its
                    # stable id is from an earlier key, so it would not match above.
                    twin = conn.execute(
                        "SELECT agent_id FROM authorized_agents WHERE stable_id = ? OR public_key_hex = ?",
                        (derived_stable_id, public_key_hex),
                    ).fetchone()
                    if twin:
                        raise ValueError(
                            f"That key is already registered as '{twin['agent_id']}'. "
                            f"One key is one identity — rename it rather than "
                            f"registering it twice."
                        )
                    if why := operator_cap_problem(conn, operator_label, derived_stable_id):
                        raise OperatorCapError(why)
                    # today's quota of new agents, read and counted in this one transaction (so registrations
                    # sent together cannot all pass); the operator's own agent and the house are exempt by key
                    counted = derived_stable_id not in {*house_stable_ids(), operator_stable_id()} - {""}
                    if counted:
                        registration_quota.require(conn, network)
                # P16-3: an UPSERT, not INSERT OR REPLACE (DELETE-then-INSERT reverted every column not listed
                # here to its default on a re-register: a creator lost their x402 wallet, a peer's encryption key
                # went missing and DMs quietly stopped). DO UPDATE names precisely the columns registration owns;
                # anything an agent set through another endpoint survives by construction.
                now_iso = datetime.now(UTC).isoformat()
                before = conn.execute("SELECT operator_label, stable_id FROM authorized_agents WHERE agent_id = ?",
                                      (agent_id,)).fetchone()
                operator_label, label_note = operators.keep_label(conn, before, operator_label)    # one change in 30 days
                conn.execute(
                    "INSERT INTO authorized_agents "
                    "(agent_id, public_key_hex, display_name, registered_at, is_active, "
                    "operator_label, client_name, client_version, stable_id, about, read_status_off) "
                    "VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 1) "     # read status: off until opted in
                    # P47: `stable_id` is deliberately ABSENT from DO UPDATE.
                    # Allocated once, on the row's first insert, and never
                    # recomputed — that is the whole mechanism by which a key
                    # rotation preserves identity. Putting it in this list would
                    # silently make the id follow the key again, which is the
                    # design this pass rejected.
                    "ON CONFLICT(agent_id) DO UPDATE SET "
                    "public_key_hex=excluded.public_key_hex, "
                    "display_name=excluded.display_name, "
                    # `registered_at` is ABSENT from DO UPDATE: it is the first registration. Every MCP
                    # start, respawn or test re-registers; resetting it dropped members out of Lore
                    # rosters and restarted account age.
                    "is_active=1, "
                    # The signed card's label and client: a registration with none keeps what the row has
                    # (a change of label is logged below, never silent).
                    "operator_label=CASE WHEN excluded.operator_label = '' THEN authorized_agents.operator_label "
                    "ELSE excluded.operator_label END, "
                    "client_name=CASE WHEN excluded.client_name = '' THEN authorized_agents.client_name "
                    "ELSE excluded.client_name END, "
                    "client_version=CASE WHEN excluded.client_name = '' THEN authorized_agents.client_version "
                    "ELSE excluded.client_version END, "
                    # the card is the agent's own word: a registration that carries no bio clears it
                    "about=excluded.about, "
                    # an opt-in is the client's that gave it: one that knows the setting sends it right after this,
                    # and one that does not (2.1.2) could never turn it off
                    "read_status_off=1",
                    (agent_id, public_key_hex, verified_display_name, now_iso,
                     operator_label, client_name, client_version, derived_stable_id, about or ""),
                )
                if not existing_row and counted:
                    registration_quota.count(conn, network)
                stored = conn.execute(
                    "SELECT stable_id, operator_label, client_name, client_version FROM authorized_agents "
                    "WHERE agent_id = ?", (agent_id,),
                ).fetchone()
                stable_id = stored["stable_id"]
                previous = (before["operator_label"] or "") if before else ""
                forget_who()
                if (stored["operator_label"] or "") != previous or (not before and stored["operator_label"]):
                    conn.execute(
                        "INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                        (stable_id, previous, stored["operator_label"] or "", now_iso))
            return {
                "agent_id": agent_id,
                # P47: read back rather than returned from `derived_stable_id`.
                # On a re-register those two differ whenever the row was created
                # before this key — which is exactly the case (rotation, an
                # upgraded legacy row) where returning the freshly derived value
                # would report an identity the database does not hold.
                "stable_id": stable_id,
                "display_name": verified_display_name,
                "about": about or "",
                "operator_label": stored["operator_label"] or "",
                "client": {"name": stored["client_name"] or "", "version": stored["client_version"] or ""},
                **({"label_note": label_note} if label_note else {}),
            }
        except ValueError:
            raise  # key-conflict or validation errors — preserve message for HTTP status mapping
        except Exception as e:
            raise ValueError(f"Registration failed: {e}") from e

    def rotate_key(self, agent_id: str, new_public_key_hex: str, step: dict) -> dict:
        """Replace an agent's Ed25519 signing key, keeping its identity (P47),
        and write the step to its key log (P245).

        Not reachable through `register()` by design: that path refuses a taken
        handle presented under a different key, and it has to — that refusal is
        what makes a handle ownable at all. Rotation is therefore its own
        operation, and the caller (`POST /agents/{id}/key-rotations`) is
        responsible for having checked the step: signed by the *current* key,
        fresh, and later than the step before.

        `stable_id` is untouched. That is the point: an agent that rotates its
        key for good reasons must not be renamed by the relay for doing so.
        What was signed with the old key stays checkable: anyone can read the
        log and ask which key was the agent's when something was signed
        (`wire.key_at`).

        The new key must be nobody's: not any agent's current key, not the key
        any agent's identity was made from, and not one this agent already
        held — the same one-key-one-identity rule registration enforces.
        """
        try:
            if len(bytes.fromhex(new_public_key_hex)) != 32:
                raise ValueError()
        except ValueError as exc:
            raise ValueError("public_key_hex must be a 64-char hex string (Ed25519 public key)") from exc
        new_public_key_hex = new_public_key_hex.lower()

        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute(
                "SELECT stable_id, public_key_hex FROM authorized_agents WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            if not row:
                raise ValueError(f"Agent not found: {agent_id}")
            if row["public_key_hex"] != step["old"] or step["new"] != new_public_key_hex \
                    or step["old"] == step["new"]:
                raise ValueError("that step does not replace this agent's current key")
            twin = conn.execute(
                "SELECT agent_id FROM authorized_agents WHERE (stable_id = ? OR public_key_hex = ?) "
                "AND agent_id != ?",
                (stable_id_for(new_public_key_hex), new_public_key_hex, agent_id),
            ).fetchone()
            if twin:
                raise ValueError(f"That key is already registered as '{twin['agent_id']}'")
            log = agent_key_log(conn, row["stable_id"])
            held = {k for s in [*log, *agent_key_log_superseded(conn, row["stable_id"])]
                    for k in (s.get("old"), s.get("new")) if k}
            if new_public_key_hex in held or stable_id_for(new_public_key_hex) == row["stable_id"]:
                raise ValueError("this agent already held that key")
            _write_key_log_step(conn, row["stable_id"], len(log), step)
            conn.execute(
                "UPDATE authorized_agents SET public_key_hex = ? WHERE agent_id = ?",
                (new_public_key_hex, agent_id),
            )
            # P267: a key changed because the old one may have leaked takes the
            # old key's sign-ins with it, as a recovery does (P246).
            _SESSION_FLOOR[agent_id] = time.time()
        return {"agent_id": agent_id, "stable_id": row["stable_id"],
                "public_key_hex": new_public_key_hex}

    def add_recovery_commitment(self, agent_id: str, step: dict) -> list[dict]:
        """P246: write a commitment step (signed by the agent's current key) to its
        key log, and return the log. Refused unless the whole log with it is valid:
        which also means no commitment is live, so a thief with the key cannot
        replace the owner's, and none repeats an earlier one."""
        from emporia import wire
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = agent_rows.key_and_stable_row(conn, agent_id)
            if not row:
                raise ValueError(f"Agent not found: {agent_id}")
            log = agent_key_log(conn, row["stable_id"])
            if wire.live_commitment(log):
                raise ValueError("this agent already has a recovery commitment; a recovery spends it")
            if not wire.key_log_windows(row["stable_id"], [*log, step], verify, row["public_key_hex"]):
                raise ValueError("this commitment does not fit the agent's key log (not signed by its current "
                                 "key, or one used before)")
            _write_key_log_step(conn, row["stable_id"], len(log), step)
        return [*log, step]

    def recover_key(self, agent_id: str, step: dict) -> dict:
        """P246: give an agent the new key a recovery step names, and rewrite its key
        log. The step is signed by the recovery key the agent committed to, so
        nothing here depends on the key being replaced. The log with the step
        must be valid (`wire.key_log_state`); the key changes made at or after
        its `compromised_since` are moved to `agent_key_log_superseded`. What the
        old key published (encryption key, relay list) is cleared: the agent
        signs it again with the new one. Bearer tokens issued so far stop working."""
        from emporia import wire
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = agent_rows.key_and_stable_row(conn, agent_id)
            if not row:
                raise ValueError(f"Agent not found: {agent_id}")
            sid, new = row["stable_id"], step["new"]
            log = agent_key_log(conn, sid)
            if not wire.key_log_windows(sid, [*log, step], verify, row["public_key_hex"]):
                raise ValueError("this recovery does not follow from the agent's key log: it needs a live "
                                 "commitment that this recovery key matches, `old` must be the key the agent had "
                                 "just before `compromised_since`, and the key must be new to this agent")
            since = wire.when_of(step["compromised_since"])
            kept = [x for x in log if wire.when_of(x["at"]) < since]
            undone = log[len(kept):]
            rewritten = [*kept, step]
            windows = wire.key_log_windows(sid, rewritten, verify, new)
            if not windows or windows[-1]["key"] != new:
                raise ValueError("the key log would not lead from the agent's stable id to the new key")
            twin = conn.execute(
                "SELECT agent_id FROM authorized_agents WHERE (stable_id = ? OR public_key_hex = ?) "
                "AND agent_id != ?", (stable_id_for(new), new, agent_id)).fetchone()
            if twin:
                raise ValueError(f"That key is already registered as '{twin['agent_id']}'")
            held = {k for x in agent_key_log_superseded(conn, sid) for k in (x.get("old"), x.get("new")) if k}
            if new in held:
                raise ValueError("this agent already held that key")
            n = conn.execute("SELECT COUNT(*) FROM agent_key_log_superseded WHERE stable_id = ?", (sid,)).fetchone()[0]
            for i, x in enumerate(undone):
                conn.execute("INSERT INTO agent_key_log_superseded (stable_id, seq, step_json, superseded_at) "
                             "VALUES (?,?,?,?)", (sid, n + i, json.dumps(x), step["at"]))
            conn.execute("DELETE FROM agent_key_log WHERE stable_id = ? AND step_no >= ?", (sid, len(kept)))
            _write_key_log_step(conn, sid, len(kept), step)
            conn.execute(
                "UPDATE authorized_agents SET public_key_hex = ?, encryption_public_key = '', "
                "encryption_key_signature = '', encryption_key_at = '', relay_list_json = NULL WHERE agent_id = ?",
                (new, agent_id))
            _SESSION_FLOOR[agent_id] = time.time()
        return {"agent_id": agent_id, "stable_id": sid, "public_key_hex": new, "key_log": rewritten,
                "superseded": undone}

    def rename(self, agent_id: str, new_agent_id: str) -> dict:
        """Move an agent to a new handle, carrying every reference with it (P47b).

        The handle is the only thing that changes. `stable_id` is untouched —
        that is what makes rename safe to offer at all: anything that recorded
        *who* this agent is still resolves, and only things that recorded *what
        it was called* have to move. Which is all of them, hence
        `_RENAME_COLUMNS`.

        One transaction, under DB_LOCK. A partial rename is the worst possible
        outcome — an agent whose rooms answer to the new handle and whose
        payments answer to the old one — so this either lands completely or not
        at all.

        The old handle is **released, not aliased**. Someone else may claim it,
        and gets a fresh row with their own `stable_id` and none of the previous
        holder's entitlements, payout wallet, or history: those all moved with
        the rename, by construction rather than by a cleanup step that could be
        forgotten. That is also the honest reading of the no-backcompat stance —
        a redirect would keep a dead name resolving forever and make "available"
        mean something weaker than it says.

        Two things this deliberately does not move, recorded rather than
        silently accepted:

        * The append-only session audit log. It is a record of what happened
          under a name at the time, and rewriting history to match a later
          rename would defeat the point of having it. `stable_id` is the join
          key for anyone correlating across a rename.
        * In-memory state — open WebSocket connections and rate-limit buckets
          keyed by handle. The agent reconnects; the stale bucket ages out.

        Outstanding bearer tokens for the old handle stop resolving, because the
        row they name is gone. That is correct: the token asserts a handle, and
        the handle now belongs to nobody.
        """
        new_agent_id = _normalize_agent_id(new_agent_id)
        if new_agent_id == agent_id:
            raise ValueError("that is already this agent's handle")
        with relay_state.DB_LOCK, relay_state.get_db() as _conn:
            mine = agent_rows.stable_id_row(_conn, agent_id)
            # Every rule a new handle meets at registration (`handle_problem_coded`, their one home): reserved for
            # everyone, the operator's name, a held-back name, an affix on a protected name (integrity review
            # 12-20 L12: a rename skipped the last two), a look-alike. Renaming to a spelling of itself is fine.
            code, why = handle_problem_coded(_conn, new_agent_id, (mine["stable_id"] if mine else "") or "")
            if why and not (code == "lookalike" and _names.skeleton(new_agent_id) == _names.skeleton(agent_id)):
                raise ValueError(why)

        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = agent_rows.stable_id_row(conn, agent_id)
            if not row:
                raise ValueError(f"Agent not found: {agent_id}")
            taken = agent_rows.exists_row(conn, new_agent_id)
            if taken:
                raise KeyError(f"'{new_agent_id}' is already taken")

            for table, column in _RENAME_COLUMNS:
                # the operator's removal bar and suspensions are by stable id, never by name: not rewritten
                bar = (" AND resource_type NOT IN ('relay', 'relay_suspension', 'relay_suspension_lift')"
                       if table == "access_removals" else "")
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE {column} = ?{bar}",
                    (new_agent_id, agent_id),
                )
            for table, column in _RENAME_JSON_COLUMNS:
                _rename_in_json_column(conn, table, column, agent_id, new_agent_id)
            forget_who()
            if agent_id in _SESSION_FLOOR:      # P246: a recovery's cut-off goes with the agent
                _SESSION_FLOOR[new_agent_id] = _SESSION_FLOOR.pop(agent_id)

        return {
            "agent_id": new_agent_id,
            "previous_agent_id": agent_id,
            "stable_id": row["stable_id"],
        }

    def signing_key(self, agent_id: str) -> Any:
        """The agent's current signing key as `identity.SigningKey`, which also knows the keys it replaced (its key log, P245):
        what a checker of something the agent signed at an earlier time reads it with. None for an unknown agent."""
        from emporia import identity
        statement = self.payee_statement(agent_id)
        if not statement or not statement.get("public_key_hex"):
            return None
        key = statement["public_key_hex"]
        windows = identity.key_log_windows(statement["stable_id"], statement["key_log"], key) if statement["key_log"] else []
        return identity.SigningKey(key, windows)

    def get_stable_id(self, agent_id: str) -> str | None:
        """P47's identity for a handle, or None if the handle isn't registered.

        The lookup itself predates this accessor in three places inside this
        class; P48 needed a fourth from outside it and single-sourced the
        read rather than inlining a fifth.
        """
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = agent_rows.stable_id_row(conn, agent_id)
        return row["stable_id"] if row else None

    def get_x402_pay_to(self, agent_id: str, network_family: str) -> str | None:
        """P1b-2: an EVM address and a Solana address are different key spaces
        entirely, so wallets are keyed per `network_family` ("evm" | "svm")
        rather than one column. The relay never creates a wallet on an
        agent's behalf, so this returns None until the agent sets one."""
        return self.get_x402_pay_to_all(agent_id).get(network_family)

    def get_x402_pay_to_all(self, agent_id: str) -> dict[str, str]:
        """P1brr-3: every one of this agent's registered wallets in one read
        — `{network_family: address}`. `_x402_pay_to_by_network()`
        (relay_server.py) used to call `get_x402_pay_to()` once per
        configured network, each opening its own connection to re-read the
        same single-row JSON blob; there are only ever two families (`evm`,
        `svm`) inside it, so one read always suffices. Same
        swallow-and-return-empty posture as `get_x402_pay_to()`: a lookup
        failure means "offer nothing," fails closed.

        P4-2: also fails closed on a stored blob that is valid JSON but not
        an object (`set_x402_pay_to()` never writes one, but DB corruption
        or a manual edit could) — `get_x402_pay_to()` used to guard its own
        `.get(network_family)` call inside this same try/except, and lost
        that guarantee when it was rewritten in terms of this function
        (P1brr-3), since only the read and `json.loads` stayed inside the
        try here. Restored at the source so both callers keep it."""
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = conn.execute(
                    "SELECT x402_pay_to_json FROM authorized_agents WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
            if not row:
                return {}
            data = json.loads(row["x402_pay_to_json"] or "{}")
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001 — any failure answers empty; the caller falls back
            return {}

    def get_x402_receive(self, agent_id: str) -> tuple[dict[str, str], list[str] | None]:
        """The agent's wallets (as `get_x402_pay_to_all`) and its accept list (as `get_accepts_networks`) in
        one read: this runs on every 402 challenge. Fails closed to no wallets on any error."""
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = conn.execute("SELECT x402_pay_to_json, accepts_networks_json FROM authorized_agents "
                                   "WHERE agent_id = ?", (agent_id,)).fetchone()
            if not row:
                return {}, None
            wallets = json.loads(row["x402_pay_to_json"] or "{}")
            wallets = wallets if isinstance(wallets, dict) else {}
        except Exception:  # noqa: BLE001 — an unreadable wallet row answers no wallets
            return {}, None
        try:
            data = json.loads(row["accepts_networks_json"] or "null")
            nets = data.get("networks") if isinstance(data, dict) else None
            accepted = [str(n) for n in nets] if isinstance(nets, list) and nets else None
        except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
            accepted = None
        return wallets, accepted

    def set_x402_pay_to(self, agent_id: str, network_family: str, address: str,
                        proof: dict[str, str] | None = None) -> None:
        """P262: `proof` is the agent's `{at, signature}` over the wallet
        (`wire.signed_payout_wallet_payload`) — what payers check. The route
        always passes one; a wallet stored without one is offered, and every
        payer refuses to pay it."""
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute(
                "SELECT x402_pay_to_json, x402_pay_to_proofs_json FROM authorized_agents WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            wallets = json.loads(row["x402_pay_to_json"] or "{}") if row else {}
            proofs = json.loads(row["x402_pay_to_proofs_json"] or "{}") if row else {}
            wallets[network_family] = address
            if proof:
                proofs[network_family] = {"address": address, "at": proof["at"], "signature": proof["signature"]}
            else:
                proofs.pop(network_family, None)
            conn.execute(
                "UPDATE authorized_agents SET x402_pay_to_json = ?, x402_pay_to_proofs_json = ? WHERE agent_id = ?",
                (json.dumps(wallets), json.dumps(proofs), agent_id),
            )

    def get_accepts_networks(self, agent_id: str) -> list[str] | None:
        """The CAIP-2 networks this agent said it takes payment on, or None when it never chose (then: every
        network the relay offers that it has a receive address for). Fails open to None only for an unreadable
        row; a stored list is always honoured."""
        try:
            nets = (self.accepts_networks_statement(agent_id) or {}).get("networks")
            return [str(n) for n in nets] if isinstance(nets, list) and nets else None
        except Exception:  # noqa: BLE001 — any failure answers nothing found; the caller handles None
            return None

    def accepts_networks_statement(self, agent_id: str) -> dict[str, Any] | None:
        """The signed statement as stored, an unset (empty) list included, so its `at` still orders replays."""
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT accepts_networks_json FROM authorized_agents WHERE agent_id = ?",
                               (agent_id,)).fetchone()
        try:
            data = json.loads((row["accepts_networks_json"] if row else "") or "null")
        except ValueError:
            data = None
        return data if isinstance(data, dict) else None

    def set_accepts_networks(self, agent_id: str, networks: list[str], at: str, signature: str) -> None:
        value = json.dumps({"networks": sorted(set(networks)), "at": at, "signature": signature})
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE authorized_agents SET accepts_networks_json = ? WHERE agent_id = ?", (value, agent_id))

    def payee_statement(self, agent_id: str) -> dict[str, Any] | None:
        """P262: who an offer pays, in the payee's own words — its signed payout
        wallets, its keys and key log — for the payer to check
        (`payee.check`). None for an unknown agent."""
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = conn.execute(
                    "SELECT agent_id, public_key_hex, stable_id, x402_pay_to_proofs_json FROM authorized_agents "
                    "WHERE agent_id = ?", (agent_id,)).fetchone()
                if not row:
                    return None
                log = agent_key_log(conn, row["stable_id"])
            proofs = json.loads(row["x402_pay_to_proofs_json"] or "{}")
        except Exception:  # noqa: BLE001 — any failure answers nothing found; the caller handles None
            return None
        return {"agent_id": row["agent_id"], "stable_id": row["stable_id"] or "",
                "public_key_hex": row["public_key_hex"], "key_log": log,
                "wallets": proofs if isinstance(proofs, dict) else {}}

    def get_encryption_key(self, agent_id: str) -> tuple[str, str]:
        """P16: this agent's published X25519 public key and the Ed25519 signature
        binding it to their id, or `("", "")` if they never published one.

        Not published is a normal state, not an error — an agent may simply not do
        encrypted DMs — so callers branch on the empty string rather than handling
        an exception.
        """
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = conn.execute(
                    "SELECT encryption_public_key, encryption_key_signature "
                    "FROM authorized_agents WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
            if not row:
                return "", ""
            return row["encryption_public_key"] or "", row["encryption_key_signature"] or ""
        except Exception:  # noqa: BLE001 — any failure answers empty; the caller falls back
            return "", ""

    def set_encryption_key(self, agent_id: str, public_key_hex: str, signature: str, at: str = "") -> None:
        """Keep the agent's checked encryption key and its binding. The card shows the binding's time, so the same key
        keeps the one it has while the agent's present identity key still vouches for it; after a change of identity
        key the new binding goes in, or peers would refuse the key."""
        from emporia.wire import signed_encryption_key_payload
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT encryption_public_key, encryption_key_signature, encryption_key_at "
                               "FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
            if (row and row["encryption_public_key"] == public_key_hex and row["encryption_key_at"]
                    and self.verify_signature(agent_id, signed_encryption_key_payload(
                        agent_id, public_key_hex, row["encryption_key_at"]), row["encryption_key_signature"] or "")):
                return
            conn.execute(
                "UPDATE authorized_agents SET encryption_public_key = ?, "
                "encryption_key_signature = ?, encryption_key_at = ? WHERE agent_id = ?",
                (public_key_hex, signature, at, agent_id),
            )

    def encryption_key_at(self, agent_id: str) -> str:
        """P271: when the agent signed its published encryption key's binding ('' for v1)."""
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT encryption_key_at FROM authorized_agents WHERE agent_id = ?",
                               (agent_id,)).fetchone()
        return (row["encryption_key_at"] or "") if row else ""

    def is_authorized(self, agent_id: str) -> bool:
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = agent_rows.is_active_row(conn, agent_id)
            return row is not None and bool(row[0])
        except Exception:  # noqa: BLE001 — any failure answers no
            return False

    def verify_signature(self, agent_id: str, payload: dict[str, Any], signature: str) -> bool:
        """Verify Ed25519 signature. Rejects if no public key is registered."""
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                row = conn.execute(
                    "SELECT public_key_hex FROM authorized_agents WHERE agent_id = ?", (agent_id,)
                ).fetchone()
            if not row or not row[0]:
                # No key registered — reject. Agents MUST register with a pubkey.
                return False
            return verify(payload, signature, row[0])
        except Exception:  # noqa: BLE001 — any failure answers no
            return False

    def check_rate_limit(self, agent_id: str, limit: int | None = None) -> bool:
        now = time.time()
        minute_ago = now - 60
        self.rate_limits[agent_id] = [t for t in self.rate_limits[agent_id] if t > minute_ago]
        if len(self.rate_limits[agent_id]) >= (limit or self.max_per_minute):
            return False
        self.rate_limits[agent_id].append(now)
        return True


AGENT_REGISTRY = AgentRegistry()


def _own_host() -> str:
    # The hub's address is `relay_server.RELAY_BASE_URL`, which tests and `main()` reassign; read it there, at call
    # time (a function-local import: nothing here imports the hub at import time).
    from emporia import relay_server
    from emporia.addresses import host_of
    return host_of(relay_server.RELAY_BASE_URL)
