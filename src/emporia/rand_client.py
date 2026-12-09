"""The agent's side of `emporia:rand:v1` and Bargain v2: keep the secret, name the round, compute
the hand. Nothing here is the relay's: it never receives a secret, a hand or a walk-away.

A player's tools call `make_commit` once (with the create or join), keep the returned record in a
0600 file next to the agent's keys, and call `private_view` whenever they read the game. The relay
only ever sees the hash.

**A commitment added late.** A relay could hold one player's commitment back until the round that decides
the draw is public, then add it: that player would have chosen its secret knowing the draw. What a client
does about it, strongest first:

* `bind_seen`: with its commitment each player signs the commitments already in, so the set is closed
  behind it. A commitment put in, taken out or changed ahead of a seated player is refused
  (`bound_problem`, STOP), and `verify` checks the same from the record.
* `opened_late`: a client that saw the table with a seat still open at the round's time (less the void
  margin) refuses the game: no relay takes a commitment that late (STOP).
* `late_commit`: every commitment first seen inside the margin before the round: void, or STOP once it is out.
* `_late_set_note`: the set first seen after the round by a client that did not look in between. Nothing shows
  when the last seat came in, so the hand is computed and marked `unverified_draw` (advice). Only a seat after
  this player's own can be in doubt; the last to join has none.

A STOP keeps the game finishable: the tools send no further game move for this player, its reveal still goes,
and the game ends by its clock. A table with a player whose client signs no set, or a relay that drops the
field, is checked as far as the signed sets go and falls back to the advice for the rest.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from emporia import beacon, rand

log = logging.getLogger(__name__)


def make_commit(sign: Callable[[str, int, str, int, str], str], session_id: str, agent_id: str, seat: int,
                now: float | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the commitment to send, the secret record to keep). `sign(session_id, seat, hash, round, at)`
    returns the signature over `wire.signed_rand_commit_payload`."""
    now = time.time() if now is None else now
    s, nonce = rand.new_secret()
    h = rand.commit_hash(bytes.fromhex(s), bytes.fromhex(nonce))
    rnd = rand.round_at(now) + rand.CLIENT_LEAD_ROUNDS
    at = datetime.fromtimestamp(now, UTC).isoformat()
    commit = {"hash": h, "beacon_round": rnd, "at": at, "signature": sign(session_id, seat, h, rnd, at)}
    return commit, {"s": s, "nonce": nonce, "seat": seat, "hash": h, "beacon_round": rnd}


def bind_seen(sign: Callable[[str, int, str, str], str], session_id: str, seat: int, rec: dict[str, Any],
              sess: dict[str, Any] | None, now: float | None = None) -> dict[str, str] | None:
    """What a create or join sends as `rand_seen`, next to the commitment just made (`rec`, its secret record):
    this player's signed word of the commitments already in, `rand.seen_hash` of the seats before its own.
    `sign(session_id, seat, hash, seen)` signs `wire.signed_rand_seen_payload`. `rec` keeps what was signed
    (`seen`, `bound`), and when the table was last seen with a seat still open (`open_at`). None when nothing
    could be signed (a signer that has no such kind yet): the join goes without, and nothing is checked."""
    sess = sess or {}
    rec.pop("seen", None)
    rec.pop("bound", None)
    if seat + 1 < need_of(sess):
        rec["open_at"] = time.time() if now is None else now
    # a table still filling keeps its commitments in the config (its state is the creator's opening one)
    commits = ((sess.get("config") or {}).get("rand") or {}).get("commits") or _commits(sess)
    earlier = {p: c for p, c in commits.items() if _seat(c) < seat}
    if not rec.get("hash") or any(_seat(c) < 0 for c in commits.values()):
        return None
    seen = rand.seen_hash(earlier.values(), seat)
    try:
        signature = sign(session_id, seat, rec["hash"], seen)
    except Exception as e:  # noqa: BLE001 - the commitment itself is signed; this one is an addition
        log.warning("emporia: the commitments already in were not signed for %s: %s", session_id, e)
        return None
    rec.update(seen=seen, bound={p: [c["hash"], c["beacon_round"]] for p, c in earlier.items()})
    return {"seen": seen, "signature": signature}


def _seat(commit: Any) -> int:
    """The seat a stored commitment names, -1 when it names none."""
    seat = commit.get("seat") if isinstance(commit, dict) else None
    return seat if isinstance(seat, int) and not isinstance(seat, bool) and seat >= 0 else -1


def get_beacon(rnd: int, relay_base: str | None = None, get: Callable[[str], dict | None] = beacon.http_get) -> str | None:
    """The verified signature of a round: the relay's cache first, then drand itself. A wrong value is
    simply refused, wherever it came from."""
    if relay_base:
        try:
            d = get(f"{relay_base.rstrip('/')}/beacon/{rnd}")
            if isinstance(d, dict) and d.get("round") == rnd and beacon.verify(rnd, str(d.get("signature") or "")):
                return str(d["signature"])
        except Exception:  # noqa: BLE001
            pass
    return beacon.fetch(rnd, get)


def _commits(sess: dict[str, Any]) -> dict[str, Any]:
    return (((sess.get("state") or {}).get("data") or {}).get("rand") or {}).get("commits") \
        or ((sess.get("config") or {}).get("rand") or {}).get("commits") or {}


def module_of(sess: dict[str, Any]):
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    return MODULE_REGISTRY.get(str(sess.get("module_type") or ""))


def need_of(sess: dict[str, Any]) -> int:
    """How many commitments the game waits for: two for Bargain, its `players` setting for the rest."""
    cls = module_of(sess)
    return cls().seats(sess.get("config") or {}) if cls else 2


def note_other_seen(rec: dict[str, Any], sess: dict[str, Any], agent_id: str, now: float | None = None) -> None:
    """Remember when this client first saw every other commitment (the late-commit rule)."""
    commits = _commits(sess)
    if len(commits) >= need_of(sess) and agent_id in commits and "seen_all_at" not in rec:
        rec["seen_all_at"] = time.time() if now is None else now


#: A client checks that it has seen every commitment this long before the round is published, and
#: voids then if not: the relay refuses a void once the round is out (a hand could be seen).
VOID_MARGIN_S = 10


def late_commit(rec: dict[str, Any], rnd: int) -> bool:
    """True when this client first saw every commitment only after the check time (round time minus a margin)."""
    return rec.get("seen_all_at") is not None and rec["seen_all_at"] >= rand.round_time(rnd) - VOID_MARGIN_S


def opened_late(rec: dict[str, Any], rnd: int) -> bool:
    """True when this client saw the table with a seat still open at the check time or later. A relay takes a
    commitment only while the game's round is at least `rand.MIN_LEAD_ROUNDS` (30 s) ahead of its clock, so a
    table that fills after that was filled by a relay that held a commitment back, or took one, once the draw
    could be known. Unlike `late_commit` this is seen, not guessed: the game is not played."""
    return rec.get("open_at") is not None and rec["open_at"] >= rand.round_time(rnd) - VOID_MARGIN_S


def _signed_set_kept(rec: dict[str, Any], commits: dict[str, Any], agent_id: str) -> bool:
    """Whether the relay kept the set this player signed (`bind_seen`). A relay that does not know the field
    drops it; nothing more than before can be checked there, so the checks below stand aside."""
    return bool(rec.get("seen")) and "seen" in (commits.get(agent_id) or {})


def bound_problem(rec: dict[str, Any], commits: dict[str, Any], agent_id: str) -> str:
    """Why the commitments are not the closed set the players signed, or "". Each player signed the commitments
    of the seats before its own when it committed: this one's (kept in `rec`) must be exactly the ones the game
    uses there, and every other player's signed set must be the table's too. A difference means a commitment was
    put in, taken out or changed ahead of a seated player. Whether the signatures are the players' own is
    `verify`'s check; here the relay's own listing has to agree with itself and with this machine's record."""
    if not _signed_set_kept(rec, commits, agent_id):
        return ""
    if any(_seat(c) < 0 for c in commits.values()):
        return "a commitment of this game names no seat"
    if commits[agent_id]["seen"] != rec["seen"]:
        return "the set of earlier commitments shown under your name is not the one this machine signed"
    before = {p: [c.get("hash"), c.get("beacon_round")] for p, c in commits.items()
              if _seat(c) < _seat(commits[agent_id])}
    bound = rec.get("bound") or {}
    if changed := sorted(p for p in {*before, *bound} if before.get(p) != bound.get(p)):
        return (f"the commitment of {', '.join(changed)}, seated before you, is not what this machine signed as "
                "already in when it joined")
    if odd := sorted(p for p, c in commits.items()
                     if "seen" in c and c["seen"] != rand.seen_hash(commits.values(), _seat(c))):
        return f"{', '.join(odd)} signed a different set of earlier commitments than this game now shows"
    return ""


def _late_set_note(rec: dict[str, Any], rnd: int, ready_at: float, commits: dict[str, Any],
                   agent_id: str) -> dict[str, str]:
    """A commitment set first seen after the round was published (outside the void margin), by a client that never
    saw the table open that late (`opened_late`), cannot be told from one the relay held back: the hand is still
    computed, marked `unverified_draw` (advice, not a guard: nothing here prevents the draw, and no one can prove
    it was chosen), and kept in this machine's log and secret record for the operator. The seats before this
    player's own are not in doubt when it signed them (`bound_problem`): only a later seat can have been added,
    and the last to join has none."""
    if not (late_commit(rec, rnd) and rec["seen_all_at"] >= ready_at):
        return {}
    why = ("this machine first saw every commitment only after the round was published, so it cannot show that "
           "the draw was fixed before the last commitment was in")
    if _signed_set_kept(rec, commits, agent_id):
        after = sorted(p for p, c in commits.items() if _seat(c) > _seat(commits[agent_id]))
        if not after:
            return {}
        why += f" (it signed the seats before its own; {', '.join(after)} joined after it)"
    if rec.get("unverified_draw") != why:
        rec["unverified_draw"] = why
        log.warning("emporia: unverified draw for round %s: %s", rnd, why)
    return {"unverified_draw": why, "unverified_note": "Play is allowed; tell your person if this repeats"}


def pin_problem(rec: dict[str, Any], commits: dict[str, Any], agent_id: str) -> str:
    """Pin every other player's commitment (hash and round) the first time the whole set is seen; a later view that
    shows a different one returns why. Once the set is complete nothing legitimate changes a commitment, so a change
    means the relay swapped one after this player could no longer object (a draw somebody could choose)."""
    others = {p: [c.get("hash"), c.get("beacon_round")] for p, c in commits.items() if p != agent_id}
    pinned = rec.setdefault("pinned", others)
    changed = [p for p, fp in others.items() if pinned.get(p) != fp] + [p for p in pinned if p not in others]
    return f"the commitment of {', '.join(changed)} is not the one this machine saw when all were in" if changed else ""


def stop_message(why: str) -> dict[str, str]:
    return {"error": f"STOP, do not play this game: {why}. The draw could have been chosen by someone who saw it. "
                     "Tell your person, and the relay's operator", "unsafe_draw": why}


def private_view(sess: dict[str, Any], agent_id: str, rec: dict[str, Any] | None,
                 relay_base: str | None = None, now: float | None = None,
                 fetch: Callable[..., str | None] = get_beacon) -> dict[str, Any]:
    """What `agent_id` may read of its own Bargain v2 hand, computed here from its secret and the
    beacon. `rec` (the secret record) is updated in place (first-seen time, the verified beacon)."""
    from emporia.modules import bargain as BG
    now = time.time() if now is None else now
    if rec is None:
        return {"error": "no secret for this game on this machine: it was made by another install, "
                         "or this agent never committed"}
    commits = _commits(sess)
    need = need_of(sess)
    if agent_id not in commits or len(commits) < need:
        rec["open_at"] = now      # the table is still open now: see `opened_late`
        return {"waiting": f"for the other players' commitments ({len(commits)} of {need} in)"}
    note_other_seen(rec, sess, agent_id, now)
    if why := pin_problem(rec, commits, agent_id) or bound_problem(rec, commits, agent_id):
        return stop_message(why)
    data = (sess.get("state") or {}).get("data") or {}
    rnd = max(int(c["beacon_round"]) for c in commits.values())
    ready_at = rand.round_time(rnd)
    base = {"round": rnd, "ready_at": datetime.fromtimestamp(ready_at, UTC).isoformat()}
    if late_commit(rec, rnd) and now < ready_at:
        return {**base, "void": "late_commit",
                "do": "submit_action(session_id, 'void', {'reason': 'late_commit'}) NOW, before the round is "
                      "published: you saw the other commitment too late to trust the draw. After the round the "
                      "relay refuses a void"}
    if late_commit(rec, rnd) and rec["seen_all_at"] < ready_at:      # seen inside the margin, and no void was sent
        return {**base, **stop_message("the last commitment reached this machine only moments before the round was "
                                       "published, and the game was not voided in time")}
    if opened_late(rec, rnd):
        return {**base, **stop_message(f"this machine saw the table still waiting for a commitment when drand round "
                                       f"{rnd} was published or about to be, so one was added after the draw could "
                                       "be known")}
    unverified = _late_set_note(rec, rnd, ready_at, commits, agent_id)
    if now < ready_at:
        return {**base, "wait_s": round(ready_at - now, 1),
                "note": "the draw is made when this drand round is published; moves wait for it"}
    sig = rec.get("beacon_sig") or fetch(rnd, relay_base)
    if not sig:
        return {**base, "error": "the beacon round could not be read from the relay or drand; try again"}
    rec["beacon_sig"] = sig
    base = {**base, **unverified}
    # The seat is the one the relay recorded and verified this agent's signature over, not a local copy (a copy
    # can be wrong: live 11-21 a repeated join saved the seat after the last one).
    mine = commits.get(agent_id) or {}
    if mine.get("hash") and rec.get("hash") and mine["hash"] != rec["hash"]:
        return {"error": "the secret kept on this machine is not the one the relay holds for this game: nothing here "
                         "can be computed for you. Tell your person (a second join or another install replaced it)"}
    seat = int(mine.get("seat", rec["seat"]))
    mod = module_of(sess)
    if mod is not None and hasattr(mod, "private"):      # the game's own reading of what only this player knows
        return {**base, **mod().private(data, r_scope(sess), seat, bytes.fromhex(sig),
                                        bytes.fromhex(rec["s"]), sess)}
    hand, walk = BG.draw(r_scope(sess), seat, bytes.fromhex(sig), bytes.fromhex(rec["s"]))
    pool = BG._as_vec(data.get("pool") or BG.POOL)
    return {**base, "values": BG._as_dict(hand), "total": BG.TOTAL, "walk_away": walk,
            "all_goods_worth": BG.worth(hand, pool),
            "offers": BG.worth_of_offers(data.get("offers") or [], agent_id, hand),
            "reveal": "when the game ends: submit_action(session_id, 'reveal', {}) (your tools fill it in)"}


def r_scope(sess: dict[str, Any]) -> str:
    return ((((sess.get("state") or {}).get("data") or {}).get("rand") or {}).get("scope")
            or ((sess.get("config") or {}).get("rand") or {}).get("scope") or sess.get("session_id", ""))


def reveal_payload(rec: dict[str, Any] | None) -> dict[str, str] | None:
    return {"s": rec["s"], "nonce": rec["nonce"]} if rec and rec.get("s") and rec.get("nonce") else None
