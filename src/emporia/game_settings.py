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
from collections.abc import Mapping
from typing import Any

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
GUARDS = (GUARD_COMMIT, GUARD_CREATION, GUARD_SEEN)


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


def guards_for(*, commits: bool, creation: bool) -> list[str]:
    """The guards of a game that commits (`commit`, `seen`) and/or names a round at creation, sorted."""
    return sorted(g for g, on in ((GUARD_COMMIT, commits), (GUARD_SEEN, commits), (GUARD_CREATION, creation)) if on)


def guards_of(module: Any, config: Mapping[str, Any] | None) -> list[str]:
    """The guards `module` declares for a game made with `config` (what `beacon_game` treats as guards)."""
    from emporia.beacon_game import creation_key
    return guards_for(commits=bool(getattr(module, "USES_RAND", False)),
                      creation=creation_key(module, dict(config or {})) is not None)


def claim_of(config: Mapping[str, Any] | None, guards: list[str]) -> dict[str, Any]:
    """The hash and the guards a create or join signs (the unsigned claim; the signature is added to it)."""
    return {"sha256": settings_sha256(config), "guards": sorted(set(guards))}


def signed_claim(claim: Mapping[str, Any], signature: str) -> dict[str, Any]:
    """`claim` with the player's signature over `settings_payload`: what a create or join sends as `settings`."""
    return {**claim, "signature": signature}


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
    return isinstance(health, Mapping) and health.get(HEALTH_FLAG) is True


def rematch_of(config: Mapping[str, Any] | None) -> str:
    """The id of the game a rematch is of ("" for any other game)."""
    ch = (config or {}).get("challenge")
    return str(ch.get("rematch_of") or "") if isinstance(ch, Mapping) else ""


def effective_config(config: Mapping[str, Any] | None, old: Mapping[str, Any] | None,
                     me: str) -> dict[str, Any] | None:
    """The config the relay will store for a create with `config`. A rematch takes its settings from the game it is of
    (what the relay copies: everything but `challenge.NOT_COPIED`), then the ones given, and names the other player
    as the opponent; the client reads that game (`old`, the session as served) and signs the settings it will have.
    None when the game is a rematch and `old` is not a game `me` played (the relay refuses it, or it cannot be read)."""
    cfg = dict(config or {})
    if not rematch_of(cfg):
        return cfg
    from emporia.challenges import NOT_COPIED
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
    from emporia import identity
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
    if missing := sorted(set(mine["guards"]) - set(claim["guards"])):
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
    return True          # a guard this release does not know: nothing to hold the record to


def finding(module: Any, session: Mapping[str, Any], keys: Mapping[str, str] | None) -> tuple[str, str] | None:
    """The settings of a beacon game's record against what its players signed: `(status, why)`, or None when every
    player signed the record's settings and the guards it signed are all there.

    FAIL: a signature that is not its player's, a hash that is not the record's settings (the relay stated other
    rules, or the signed ones were changed), or a signed guard the record does not carry. "unchecked": a player who
    signed no claim (a 2.1.2 client, or a record with no signed entries), or signatures that were not checked."""
    from emporia import identity
    from emporia.beacon_game import FAIL, UNCHECKED, signed_commitments
    players = list(session.get("participants") or [])
    creation = session.get("creation") or {}
    joins = creation.get("joins") or {}
    creator = str(creation.get("creator") or (players[0] if players else ""))
    terms = (session.get("payment_rules") or {}).get("signed_terms")
    want = settings_sha256(session.get("config"))
    expected = guards_of(module, session.get("config"))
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
    if unsigned:
        return UNCHECKED, (f"{', '.join(unsigned)} signed no settings (a 2.1.2 client, or a record that carries no "
                           "signed entries): the rules the record states are the relay's word for them")
    if said:
        return UNCHECKED, "; ".join(dict.fromkeys(said))
    return None
