"""The settings a game is checked under, signed by its players (B-VERIFY-11, B-ROUND-4, B-N1-4).

A record's `config` is stored and served by the relay. Every check of a beacon game (the players, the dice, the
battlefields, the limits, `practice`, and dealt Blotto's `weights_round`) runs under it, so a relay that changed it
after the game could make a forged record read "ok". From 2.1.3 a create and a join can carry a claim:

    {"sha256": settings_sha256(config), "guards": [...], "signature": ...}

The signature is the player's, over the v3 create or v2 join payload (`wire.signed_session_create_settings_payload`,
`wire.signed_session_join_settings_payload`), made in addition to the 2.1.2 entry signature, which stays as it was
(so a 2.1.2 reader checks the same entry it always did, and takes the claim for a field it does not know). A verifier (`finding`, called from `beacon_game.check_record`) checks
each player's claim against the record: a hash that is not the record's settings, or a signed guard the record no
longer carries, FAILS; a player who signed no claim (a 2.1.2 client) makes the record "unverified", never "fail"
for that alone. Pure: stdlib and the pure modules `canonical`, `wire`, `identity`.

The settings are the config without what the relay writes or the table's own keys that decide no draw and no
result (`EXCLUDED`); a named opponent makes it a table of two (`players`: 2, as the relay sets it).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from emporia import compat
from emporia.canonical import canonical_lenient as canonical

#: What /health says of a relay that takes a signed settings claim with a create and a join.
HEALTH_FLAG = "settings_signing"
#: The error code of a create whose claim is not the settings the relay would store.
ERR_SETTINGS_DIFFER = "settings_differ"

#: Config keys that are not settings: the relay's record of the commitments (`rand`), and the table's own keys (who
#: may join, the challenge the relay rewrites, table talk the relay turns on by default).
EXCLUDED = ("rand", "chat", "challenge", "opponent", "invite", "open_seats")

#: The guards a player can hold a game to. `commit`: every player's signed commitment is in the record; `seen`: each
#: commitment carries the signed set of earlier ones; `creation`: the game names its round at creation
#: (`weights_round`) and that round is the signed one.
GUARD_COMMIT, GUARD_SEEN, GUARD_CREATION = "commit", "seen", "creation"
#: A rule marker, not a guard on the record: a 2.1.3 client of a game that has a rule newer than 2.1.2's
#: (`module.WITHHOLD_V2`, Liar's dice B-WITHHOLD-2) signs it. The table is scored by the new rule exactly when every
#: player's signed claim carries it; otherwise as 2.1.2 scored. Never required of a player (a claim without it is
#: not "unverified" for that alone).
GUARD_WITHHOLD = "withhold-v2"
#: A second marker (B-WITNESS-8): a 2.1.3 client of a game that draws signs it, meaning "I sign a witness on every act of
#: this game". A verifier then reads an act of that seat with no witness as a FAIL (a witness taken off, or an act not its
#: client's), where for a seat without the guard it stays "unverified" (a 2.1.2 client signs no witness). A record with no
#: claim, or a claim without it (made before this guard), is never failed for that. Like `withhold-v2` it is not a thing to
#: find in the record, and `guards_of` (what the record carries) leaves it out: it is the client's, `guards_for(witness=)`.
GUARD_WITNESS = "witness"
#: A third marker (B-DUE-1): "my game's deadlines are drand rounds fixed by signed data" (`clock_rounds`). It binds exactly when
#: every seat's signed claim carries it (`marked(..., GUARD_CLOCK_ROUNDS)`), so a table with a 2.1.2 seat, whose client signs no
#: claim, plays by the relay's clock as before. Not a thing to find in the record (`guards_of` leaves it out), like the two above.
GUARD_CLOCK_ROUNDS = "clock-rounds"
#: Where the relay states, in `state.metadata`, that a table is held to due rounds (`due_rounds.KEY`, `rand_game.ruled`): true
#: exactly when every seat's signed claim carries `clock-rounds`. `finding` fails a stored value that differs.
CLOCK_ROUNDS_KEY = "clock_rounds"
#: The `/health` flag of a relay that holds such tables to their rounds: a client signs the guard only for a relay that says so.
HEALTH_CLOCK_ROUNDS = "clock_rounds"
GUARDS = (GUARD_COMMIT, GUARD_CREATION, GUARD_SEEN, GUARD_WITHHOLD, GUARD_WITNESS, GUARD_CLOCK_ROUNDS)
#: Where the relay states the outcome in the table's `state.metadata`; `finding` fails a record whose stored value is
#: not what the players' signed claims say.
WITHHOLD_KEY = "withhold_v2"


def settings_of(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """The part of `config` every check runs under. A named opponent makes a table of two: the relay sets `players`
    to 2 for it, so the client and a verifier both take 2 here."""
    cfg = dict(config or {})
    out = {k: v for k, v in cfg.items() if k not in EXCLUDED}
    if isinstance(cfg.get("opponent"), str) and cfg["opponent"].strip():
        out["players"] = 2
    return out


def settings_sha256(config: Mapping[str, Any] | None) -> str:
    return hashlib.sha256(canonical(settings_of(config)).encode()).hexdigest()


#: Where a client keeps, in its own record of a game (the file its secret is in), the hash of the settings it signed at its
#: create or join (`note_signed`), and the transient key a signed-end hook reads those settings under (`kept_settings`).
KEPT_KEY = "settings_sha256"
SIGNED_SETTINGS_KEY = "_signed_settings"


def note_signed(saved: dict[str, Any] | None, claim: Any, on: bool = True) -> None:
    """Record in this game's record (`saved`, in place) the hash of the settings this client signed (`claim`, as made or
    as signed), or, `on` False, that the claim was not taken. Written from the client's own claim, never from what a
    relay serves."""
    if saved is None or not isinstance(claim, Mapping) or not isinstance(claim.get("sha256"), str):
        return
    if on:
        saved[KEPT_KEY] = claim["sha256"]
    else:
        saved.pop(KEPT_KEY, None)


def kept_settings(rec: Mapping[str, Any] | None, config: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The settings of `config` (as a relay serves it) when they are the ones this client signed (`rec`, its own record:
    `note_signed`), else None: a served limit or count decides nothing a secret depends on unless its hash is the signed
    one. The ONE place a client reads a setting as signed."""
    kept = (rec or {}).get(KEPT_KEY)
    if not isinstance(kept, str) or not kept or not isinstance(config, Mapping):
        return None
    try:
        return settings_of(config) if settings_sha256(config) == kept else None
    except (TypeError, ValueError):
        return None


def guards_for(*, commits: bool, creation: bool, withhold: bool = False, witness: bool = False,
               clock_rounds: bool = False) -> list[str]:
    """The guards of a game that commits (`commit`, `seen`) and/or names a round at creation, sorted, the
    `withhold-v2` marker of a game that has that rule, the `witness` marker of a client that signs a witness on every
    act (a game that draws, on a relay that takes one), and the `clock-rounds` marker of a client that holds the game to
    deadlines in drand rounds (on a relay that says it does)."""
    return sorted(g for g, on in ((GUARD_COMMIT, commits), (GUARD_SEEN, commits), (GUARD_CREATION, creation),
                                  (GUARD_WITHHOLD, withhold), (GUARD_WITNESS, witness),
                                  (GUARD_CLOCK_ROUNDS, clock_rounds)) if on)


def signs_witness(session: Mapping[str, Any] | None, player: str) -> bool:
    """Whether `player`'s signed settings, as the record serves them, carry the `witness` guard: every act of that seat
    must carry a witness. The signature over the claim is `finding`'s check (a guard added or taken off breaks it); a
    reader that does not check it (no keys) reads no witness either."""
    claim = ((((session or {}).get("creation") or {}).get("joins") or {}).get(player) or {}).get("settings")
    return isinstance(claim, Mapping) and isinstance(claim.get("guards"), list) and GUARD_WITNESS in claim["guards"]


def withholds(module: Any) -> bool:
    """Whether `module` (a class or an instance) has the B-WITHHOLD-2 rule that a claim marks (`WITHHOLD_V2`)."""
    return bool(getattr(module, "WITHHOLD_V2", False))


def keeps_clock_rounds(module: Any) -> bool:
    """Whether `module` (a class or an instance) has deadlines a table can be held to as drand rounds (`CLOCK_ROUNDS`)."""
    return bool(getattr(module, "CLOCK_ROUNDS", ""))


def marked(claims: Mapping[str, Any] | None, players: list[str], guard: str = GUARD_WITHHOLD) -> bool:
    """Whether every player's signed claim carries the rule marker `guard` (`withhold-v2` unless another is named, such as
    `clock-rounds`): the table is then held to that rule. One seat without it (a 2.1.2 client signs no claim) and it is not."""
    return bool(players) and all(
        isinstance((claims or {}).get(p), Mapping) and guard in ((claims or {})[p].get("guards") or [])
        for p in players)


def guards_of(module: Any, config: Mapping[str, Any] | None) -> list[str]:
    """The guards `module` declares for a game made with `config` (what `beacon_game` treats as guards)."""
    from emporia.beacon_game import creation_key
    return guards_for(commits=bool(getattr(module, "USES_RAND", False)),
                      creation=creation_key(module, dict(config or {})) is not None, withhold=withholds(module))


def claim_of(config: Mapping[str, Any] | None, guards: list[str]) -> dict[str, Any]:
    """The hash and the guards a create or join signs (the unsigned claim; the signature is added to it)."""
    return {"sha256": settings_sha256(config), "guards": sorted(set(guards))}


def signed_claim(claim: Mapping[str, Any], signature: str) -> dict[str, Any]:
    """`claim` with the player's signature over `settings_payload`: what a create or join sends as `settings`."""
    return {**claim, "signature": signature}


def claim_from_health(health: Any, config: Mapping[str, Any] | None, *, commits: bool, creation: bool,
                      withhold: bool = False, witness: bool = False, clock_rounds: bool = False) -> dict[str, Any] | None:
    """The unsigned settings claim a create or join signs, from the relay's `/health` already read, or None: no
    settings to sign (a rematch's are not stored yet), or the relay does not say it keeps claims (a 2.1.2 relay: the
    2.1.2 entry is sent as it was). The `witness` guard (B-WITNESS-8) is signed only where this client will sign a witness
    with every act, i.e. the relay takes one (`turn_witness.takes`). The one rule the agent's tools and the SDK share;
    each reads /health its own way and passes the answer. The `clock-rounds` guard (B-DUE-1) is signed by a game that has
    a deadline schedule (`keeps_clock_rounds`), and only for a relay whose `/health` says it holds such tables to rounds."""
    from emporia import turn_witness
    if config is None or not kept_by(health):
        return None
    return claim_of(config, guards_for(commits=commits, creation=creation, withhold=withhold,
                                       witness=witness and turn_witness.takes(lambda _path: health),
                                       clock_rounds=clock_rounds and isinstance(health, Mapping)
                                       and health.get(HEALTH_CLOCK_ROUNDS) is True))


def create_settings(claim: Mapping[str, Any], sign: Callable[..., str], session_id: str, creator: str,
                    module_type: str, at: str, terms: Any) -> dict[str, Any]:
    """The `settings` a create sends: `claim` signed with the creator's `session-create-settings` entry. `sign(*parts)`
    signs for this agent."""
    return signed_claim(claim, sign("session-create-settings", session_id, creator, module_type, at, terms,
                                    claim["sha256"], claim["guards"]))


def creator_of(session: Mapping[str, Any] | None) -> str:
    """Who made the table `session` shows: the creation's creator, else the first seat."""
    session = session or {}
    return str((session.get("creation") or {}).get("creator") or (session.get("participants") or [""])[0])


def join_settings(session: Mapping[str, Any] | None, claim: Mapping[str, Any], session_id: str, me: str, at: str,
                  creator_key: Any, sign: Callable[..., str]) -> tuple[dict[str, Any] | None, str]:
    """What a join sends as `settings`, as `(settings, "")`, or `(None, why)` when the creator's own claim does not agree
    (`creator_problem`: nothing is committed or sent). `creator_key` is the public key of `creator_of(session)`, read by
    the caller; `sign(*parts)` signs for this agent."""
    if why := creator_problem(session or {}, claim, creator_key):
        return None, why
    return signed_claim(claim, sign("session-join-settings", session_id, me, at, claim["sha256"],
                                    claim["guards"])), ""


def claim_problem(claim: Any) -> str:
    """Why a claim is not one (the relay's refusal), or ""."""
    if not isinstance(claim, Mapping) or set(claim) != {"sha256", "guards", "signature"}:
        return "settings is {sha256, guards, signature}"
    sha = claim["sha256"]
    if not (isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        return "settings.sha256 is 64 lowercase hex characters"
    guards = claim["guards"]
    if not (isinstance(guards, list) and all(isinstance(g, str) for g in guards)
            and guards == sorted(set(guards)) and len(guards) <= 16):
        return "settings.guards is a sorted list of distinct names"
    if not (isinstance(claim["signature"], str) and 16 <= len(claim["signature"]) <= 512):
        return "settings.signature is the player's signature over the settings payload"
    return ""


def kept_by(health: Any) -> bool:
    """Whether the relay with this /health answer takes a signed settings claim."""
    return compat.says(health, HEALTH_FLAG)


def signed_by(session: Mapping[str, Any] | None, player: str) -> bool:
    """Whether `player`'s entry into the game carries a signed settings claim: it is a 2.1.3 client. The ONE predicate that
    tells a 2.1.3 player from a 2.1.2 one (a 2.1.2 client signs none): the relay reads it where it keeps the claims
    (`payment_rules.signed_settings`), a verifier where the record serves them (`creation.joins`); either is enough."""
    s = session or {}
    served = ((s.get("creation") or {}).get("joins") or {}).get(player)
    kept = ((s.get("payment_rules") or {}).get("signed_settings") or {}).get(player)
    return bool((isinstance(served, Mapping) and served.get("settings")) or kept)


PROVEN, REFUTED, UNKNOWN = "proven", "refuted", "unknown"


def proven_unsigned(session: Mapping[str, Any], player: str, key: Any,
                    log: list[dict[str, Any]] | None) -> tuple[str, str]:
    """`(PROVEN | REFUTED | UNKNOWN, why)`: whether `player` is shown to be a 2.1.2 client, the only seat whose leave the
    relay may take on its own word (`leavers.UNSIGNED_LEAVE`). THE one reading: the relay's acceptance, `leavers.counts_as_left`
    (a client deciding to reveal) and the verifiers (`leavers.unsigned_findings`) all call it.

    No signature can prove a seat is 2.1.2: a 2.1.3 client signs the 2.1.2 entry (the v1 create or join) as well as its
    settings claim, so a v1 entry that verifies says only that the seat really entered (a relay cannot make one for a seat
    that did not), and a relay can drop the claim it serves. What a relay can neither make nor change is what the seat
    itself signed. So the seat is REFUTED (a 2.1.3 client, whatever is served) when it carries a settings claim, when its
    served entry does not verify under `key` (the key the caller already checks that player's moves with), or when the log
    holds an act only a 2.1.3 client signs: a witness in its payload, a closed-table confirmation or a round proof. It is
    PROVEN when its v1 entry verifies, no claim is served, and it has signed no such act; UNKNOWN (never counted by a client,
    "unchecked" in a verifier) when there is no served entry or key to read. PROVEN is evidence, not a signature: a 2.1.3
    player that has signed nothing yet beyond its entry, with its claim stripped, cannot be told from a 2.1.2 one (see
    B-BIND-5)."""
    from emporia import beacon_game, turn_witness, wire
    identity = beacon_game.signatures()
    from emporia.game_kit import leavers
    if signed_by(session, player):
        return REFUTED, f"{player}'s entries carry signed settings (a 2.1.3 client)"
    creation = session.get("creation") or {}
    j = (creation.get("joins") or {}).get(player) or {}
    stable = str(j.get("stable_id") or "")
    for e in log or []:
        if not isinstance(e, dict) or e.get("genesis") or leavers.is_unsigned_leave(e):
            continue
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        by = str(pl.get("agent_id") or "") if leavers.not_a_move(e) else str(e.get("sender") or "")
        if by != player and not (stable and str(e.get("stable_id") or pl.get("stable_id") or "") == stable):
            continue
        if leavers.is_confirm(e) or leavers.is_round_proof(e) or turn_witness.of(e) is not None:
            return REFUTED, f"{player} signed an act only a 2.1.3 client signs ({e.get('action')})"
    at, sig = str(j.get("at") or ""), str(j.get("signature") or "")
    if not (at and sig and stable):
        return UNKNOWN, f"the record serves no signed entry of {player}'s to read"
    if not key:
        return UNKNOWN, f"no key of {player}'s to check its entry with"
    players = list(session.get("participants") or [])
    creator = str(creation.get("creator") or (players[0] if players else ""))
    sid = str(session.get("session_id") or "")
    payload = (wire.signed_session_create_payload(sid, stable, str(session.get("module_type") or ""), at,
                                                  (session.get("payment_rules") or {}).get("signed_terms"))
               if player == creator else wire.signed_session_join_payload(sid, stable, at))
    at_key = identity.signing_key_for(key, at)
    if not (at_key and identity.verify(payload, sig, at_key)):
        return REFUTED, f"{player}'s served entry is not its signature"
    return PROVEN, ""


#: Config keys a rematch does not copy from the game it repeats (the draw, the challenge, who was invited, open seats):
#: the relay's rematch (`emporia.challenges`) and the settings a client signs for it read this one list.
NOT_COPIED = ("rand", "challenge", "opponent", "invite", "open_seats")


def rematch_of(config: Mapping[str, Any] | None) -> str:
    """The id of the game a rematch is of ("" for any other game)."""
    ch = (config or {}).get("challenge")
    return str(ch.get("rematch_of") or "") if isinstance(ch, Mapping) else ""


def effective_config(config: Mapping[str, Any] | None, old: Mapping[str, Any] | None,
                     me: str) -> dict[str, Any] | None:
    """The config the relay will store for a create with `config`. A rematch takes its settings from the game it is of
    (what the relay copies: everything but `NOT_COPIED`), then the ones given, and names the other player
    as the opponent; the client reads that game (`old`, the session as served) and signs the settings it will have.
    None when the game is a rematch and `old` is not a game `me` played (the relay refuses it, or it cannot be read)."""
    cfg = dict(config or {})
    if not rematch_of(cfg):
        return cfg
    players = list((old or {}).get("participants") or [])
    if not old or me not in players or len(players) != 2:
        return None
    out = {**{k: v for k, v in (old.get("config") or {}).items() if k not in NOT_COPIED},
           **{k: v for k, v in cfg.items() if k != "challenge"}}
    out["opponent"] = next(p for p in players if p != me)
    out["challenge"] = cfg["challenge"]
    return out


def settings_payload(creator: bool, session_id: str, stable_id: str, module_type: str, at: str,
                     terms: Mapping[str, Any] | None, claim: Mapping[str, Any]) -> dict[str, Any]:
    """What a player signs to put its settings claim on its entry: the v3 create payload for the creator, the v2 join
    payload for anyone else (`wire`). It names the same game, stable id and time as the entry's own signature."""
    from emporia import wire
    sha, guards = str(claim.get("sha256") or ""), list(claim.get("guards") or [])
    if creator:
        return wire.signed_session_create_settings_payload(session_id, stable_id, module_type, at,
                                                           dict(terms) if terms else None, sha, guards)
    return wire.signed_session_join_settings_payload(session_id, stable_id, at, sha, guards)


def creator_problem(session: Mapping[str, Any], mine: Mapping[str, Any], creator_key: Any) -> str:
    """Why a client about to join `session` (as served) must not: on a relay that takes settings claims, the creator's
    claim must be there, be the creator's own signature (under its pinned key, `creator_key`), and say the settings and the
    guards the joiner is about to sign (`mine`, from `claim_of`). "" when it does. A relay that serves the creator's
    entry with other settings, or none, gets no join: what the joiner signs is what the creator signed."""
    from emporia import beacon_game
    identity = beacon_game.signatures()
    players = list(session.get("participants") or [])
    creation = session.get("creation") or {}
    creator = str(creation.get("creator") or (players[0] if players else ""))
    entry = (creation.get("joins") or {}).get(creator) or {}
    claim = entry.get("settings")
    if not claim:
        return (f"{creator}, who made this game, signed no settings for it (a 2.1.2 client, or a relay that dropped them): "
                "what its rules are is the relay's word, so nothing was joined")
    if why := claim_problem(claim):
        return f"the settings {creator} signed are malformed ({why}): nothing was joined"
    if claim["sha256"] != mine["sha256"]:
        return (f"the settings {creator} signed are not the ones this game shows ({session.get('session_id')}): the relay "
                "states other rules than its creator agreed to, so nothing was joined")
    if missing := sorted(set(mine["guards"]) - set(claim["guards"]) - {GUARD_WITHHOLD, GUARD_WITNESS, GUARD_CLOCK_ROUNDS}):
        return f"{creator} did not sign the guard(s) {', '.join(missing)} this game carries: nothing was joined"
    at = str(entry.get("at") or "")
    if not creator_key:
        return f"no key of {creator}'s to check its signed settings with: nothing was joined"
    key = identity.signing_key_for(creator_key, at) if at else creator_key
    terms = (session.get("payment_rules") or {}).get("signed_terms")
    payload = settings_payload(True, str(session.get("session_id") or ""), str(entry.get("stable_id") or ""),
                               str(session.get("module_type") or ""), at, terms, claim)
    if not (key and identity.verify(payload, str(claim["signature"]), key)):
        return f"the settings {creator} is said to have signed do not verify under its key: nothing was joined"
    return ""


def _present(guard: str, player: str, module: Any, session: Mapping[str, Any], by_player: Mapping[str, Any]) -> bool:
    cfg = session.get("config") or {}
    if guard == GUARD_COMMIT:
        return player in by_player
    if guard == GUARD_SEEN:
        c = by_player.get(player) or {}
        return "seen" in c and bool(c.get("seen_signature"))
    if guard == GUARD_CREATION:
        from emporia.beacon_game import creation_key
        key = creation_key(module, dict(cfg))
        return key is not None and cfg.get(key) is not None
    return True          # the withhold marker is a rule, not a thing to find in the record; and a guard this release does not know: nothing to hold the record to


_RAISED = object()


def _start_data(module: Any, players: list[str], config: Mapping[str, Any]) -> dict[str, Any] | None:
    """The data of the state the game starts from under `config`, as a relay stores it (through JSON), or None when the
    module cannot make one from this record."""
    import json
    try:
        data = json.loads(json.dumps(module.initial_state(list(players), dict(config)).data, default=str))
    except Exception:  # noqa: BLE001 - a record the module cannot start from is answered by the other checks
        return None
    return data if isinstance(data, dict) else None


def _is_setting(module: Any, players: list[str], config: Mapping[str, Any], key: str, start: Any, stored: Any) -> bool:
    """Whether the game's start takes a setting named `key` into its state under that name: for a number or a yes/no
    (`start`, the value the record's settings give), asked with other values of its kind, it stores another or refuses;
    for anything else, asked with the value the record stores, it stores exactly that. A key the play moves does not
    answer to a setting of its name. No clock is read into a number or a yes/no, so the answer is the same every time."""
    if isinstance(start, (bool, int, float)):
        others = [not start] if isinstance(start, bool) else [start + 1, start - 1]
        return any((_start_data(module, players, {**config, key: v}) or {}).get(key, _RAISED) != start for v in others)
    probe = (_start_data(module, players, {**config, key: stored}) or {}).get(key, _RAISED)
    return probe == stored and type(probe) is type(stored)


def state_problem(module: Any, session: Mapping[str, Any]) -> str:
    """Why the state a record stores runs under a rule its settings do not give, or "" (B-VERIFY-11).

    A game copies its settings into its state when it starts (`initial_state`: the dice, `ones_wild`, the spread, the
    limits, `practice`, under the setting's own name) and every rule, the relay's settle and every check read that
    copy from then on. The players signed the settings (`config`), never the state, so a relay that changed only the
    copy changed the rules of a signed game: Liar's dice with `ones_wild` flipped in the state gave the other seat
    the win and every reader the same verdict as before (audit 12-22).

    For every game, with nothing for a game to declare: the state the game starts from under the record's settings is
    computed again, and a key of it that the stored state holds with another value (or, for a number or a yes/no, as
    another type), or lacks, FAILS when it is a setting (`_is_setting`). A key the play moves (the bids, whose turn, a
    time) is no setting and is left alone, and so is a key only the stored state has. A game version's starting rules are
    therefore FROZEN once a release carried it: another default, or a rule that is new in the state, would fail its own
    honest older games. That takes a new game version (`tests/test_rules_are_frozen.py`). No game changes a
    setting of its state after the start; one that did would fail its own honest game
    (`tests/test_honest_games_read_ok.py`)."""
    config = session.get("config") or {}
    players = list(session.get("participants") or [])
    data = (session.get("state") or {}).get("data")
    if not isinstance(data, Mapping) or not isinstance(config, Mapping) or not players:
        return ""
    start = _start_data(module, players, config)
    for k in sorted(start or {}):
        if k in EXCLUDED:
            continue
        if k not in data:
            # a rule read from a state that lacks it falls back to a default (`ones_wild` to "no"): taken out is changed
            if _is_setting(module, players, config, k, start[k], start[k]):
                return (f"the state this record stores has no {k}, which the settings the record is checked under give as "
                        f"{start[k]!r}: a rule was taken out of the stored state, which no player signed")
            continue
        same = data[k] == start[k] and (type(data[k]) is type(start[k]) or not isinstance(start[k], (bool, int, float)))
        if not same and _is_setting(module, players, config, k, start[k], data[k]):
            return (f"the state this record stores runs under {k} = {data[k]!r}, and the settings the record is "
                    f"checked under give {k} = {start[k]!r}: a rule was changed in the stored state, which no "
                    "player signed")
    return ""


def finding(module: Any, session: Mapping[str, Any], keys: Mapping[str, str] | None) -> tuple[str, str] | None:
    """The settings of a beacon game's record against what its players signed: `(status, why)`, or None when every
    player signed the record's settings and the guards it signed are all there.

    FAIL: a signature that is not its player's, a hash that is not the record's settings (the relay stated other
    rules, or the signed ones were changed), or a signed guard the record does not carry. "unchecked": a player who
    signed no claim (a 2.1.2 client, or a record with no signed entries), or signatures that were not checked."""
    from emporia import beacon_game
    identity = beacon_game.signatures()
    from emporia.beacon_game import FAIL, UNCHECKED, signed_commitments
    players = list(session.get("participants") or [])
    creation = session.get("creation") or {}
    joins = creation.get("joins") or {}
    creator = str(creation.get("creator") or (players[0] if players else ""))
    terms = (session.get("payment_rules") or {}).get("signed_terms")
    want = settings_sha256(session.get("config"))
    expected = [g for g in guards_of(module, session.get("config")) if g != GUARD_WITHHOLD]
    by_player: dict[str, Any] = {}
    if any(isinstance((joins.get(p) or {}).get("settings"), Mapping) for p in players):
        found, _, problem = signed_commitments(dict(session))
        by_player = {} if problem else found          # a record that cannot say whose they are is answered elsewhere
    unsigned: list[str] = []
    said: list[str] = []
    for p in players:
        j = joins.get(p) or {}
        claim = j.get("settings")
        if not claim:
            unsigned.append(p)
            continue
        if why := claim_problem(claim):
            return FAIL, f"{p}'s signed settings are malformed ({why})"
        if keys is None:
            said.append("the signatures over the settings were not checked (no keys)")
        else:
            key = keys.get(p)
            if not key:
                return UNCHECKED, f"no public key for {p} to check its signed settings"
            if not j.get("stable_id"):          # the signed payload names it: without it there is nothing to check
                return UNCHECKED, f"the record gives no stable id for {p}, so its signed settings cannot be checked"
            at = str(j.get("at") or "")
            payload = settings_payload(p == creator, str(session.get("session_id") or ""), str(j.get("stable_id") or ""),
                                       str(session.get("module_type") or ""), at, terms, claim)
            at_key = identity.signing_key_for(key, at) if at else key
            if not (at_key and identity.verify(payload, str(claim["signature"]), at_key)):
                return FAIL, f"{p}'s signed settings are not covered by its signature"
        if claim["sha256"] != want:
            return FAIL, (f"{p} signed settings that are not the ones this record is checked under: the rules the "
                          "record states (players, dice, battlefields, limits, the round named at creation) are "
                          "not the ones its player agreed to")
        for g in claim["guards"]:
            if g in (GUARD_COMMIT, GUARD_SEEN) and not by_player:
                continue
            if not _present(g, p, module, session, by_player):
                return FAIL, f"{p} signed that this game carries '{g}', and the record does not"
        if missing := sorted(set(expected) - set(claim["guards"])):
            said.append(f"{p} did not sign the guard(s) {', '.join(missing)} this game carries")
    if withholds(module) and not unsigned:
        stored = ((session.get("state") or {}).get("metadata") or {}).get(WITHHOLD_KEY) is True
        if stored != marked({p: (joins.get(p) or {}).get("settings") for p in players}, players):
            return FAIL, ("the table's scoring rule for a refused reveal is not the one its players signed: the new rule "
                          "binds exactly when every player's signed settings carry '" + GUARD_WITHHOLD + "'")
    if keeps_clock_rounds(module):     # (a flag on a table with an unsigned seat fails too: `marked` is false then)
        stored = ((session.get("state") or {}).get("metadata") or {}).get(CLOCK_ROUNDS_KEY) is True
        if stored != marked({p: (joins.get(p) or {}).get("settings") for p in players}, players, GUARD_CLOCK_ROUNDS):
            return FAIL, ("the table's deadlines are not the ones its players signed: they are drand rounds exactly when every "
                          "player's signed settings carry '" + GUARD_CLOCK_ROUNDS + "'")
    if unsigned:
        return UNCHECKED, (f"{', '.join(unsigned)} signed no settings (a 2.1.2 client, or a record that carries no "
                           "signed entries): the rules the record states are the relay's word for them")
    if said:
        return UNCHECKED, "; ".join(dict.fromkeys(said))
    return None
