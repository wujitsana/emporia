"""The agent's side of `emporia:rand:v1` and Bargain v2: keep the secret, name the round, compute
the hand. Nothing here is the relay's: it never receives a secret, a hand or a walk-away.

A player's tools call `make_commit` once (with the create or join), keep the returned record in a
0600 file next to the agent's keys, and call `private_view` whenever they read the game. The relay
only ever sees the hash. The order of those steps (what a create and a join carry, the signed set, the kept
note, the round a move names, the wait for a gate, when a move is refused) is written once, in
`emporia.rand_moves`: the tools and the SDK call `make_commit`, `bind_seen` and `note_kept` only through it.

**A commitment added late.** A relay could hold one player's commitment back until the round that decides
the draw is public, then add it: that player would have chosen its secret knowing the draw. What a client
does about it, strongest first:

* `bind_seen`: with its commitment each player signs the commitments already in, so the set is closed
  behind it. A commitment put in, taken out or changed ahead of a seated player is refused
  (`bound_problem`), and `verify` checks the same from the record. Found before the round is published, the
  refusal is a void (the game ends with no loser); after it, a STOP. A relay refuses a signed set that is not
  its table's at the join, so a player cannot stop a table with a wrong one; a client also joins no table that
  already shows one (`table_problem`), and holds a relay to the set it kept at the join (`note_kept`).
* `opened_late`: a client that saw the table with a seat still open at the round's time (less the void
  margin) refuses the game: no relay takes a commitment that late (STOP). A machine whose clock runs ahead
  of drand's rounds (`clock_ahead_s`) cannot tell, and gets the advice below instead.
* `turn_sight`: the same sight per turn, in a game with a draw per turn: a turn seen not yet made when the round it
  then named was already published (STOP; advice where the round was only near, or this machine's clock cannot be
  vouched for).
* `late_commit`: every commitment first seen inside the margin before the round: void while the relay takes one
  (until `rand.VOID_CUTOFF_S` before the round), STOP from then on.
* `_late_set_note`: the set first seen after the round by a client that did not look in between. Nothing shows
  when the last seat came in, so the hand is computed and marked `unverified_draw` (advice). Only a seat after
  this player's own can be in doubt; the last to join has none.

A STOP keeps the game finishable: the tools send no further game move for this player, its reveal still goes,
and the game ends by its clock. A table with a player whose client signs no set, or a relay that drops the
field, is checked as far as the signed sets go and falls back to the advice for the rest.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from emporia import beacon, beacon_clock, rand, rand_confirm, round_gate, turn_witness

log = logging.getLogger(__name__)


def make_commit(sign: Callable[[str, int, str, int, str], str], session_id: str, agent_id: str, seat: int,
                now: float | None = None, ahead: int = 0, game: Any = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the commitment to send, the secret record to keep). `sign(session_id, seat, hash, round, at)`
    returns the signature over `wire.signed_rand_commit_payload`. `ahead`: rounds to name further out, when the relay's
    clock was read that far ahead of this one's (`round_gate.relay_ahead`). The round is named by `now` (this machine's
    clock when None), or by what the beacon proves when that is later, with the clock compared with drand first
    (`beacon_clock.compared`): the one place a commitment's round is named."""
    beacon_clock.compared()
    now = beacon_clock.now(now)
    s, nonce = rand.new_secret()
    links = getattr(game, "COMMIT_CHAIN", 0)      # a chain game commits to the first link, its secret the last
    h = rand.commit_hash(game().committed_secret(bytes.fromhex(s)) if links else bytes.fromhex(s), bytes.fromhex(nonce))
    rnd = round_gate.name("commit", now, ahead=ahead)
    at = datetime.fromtimestamp(now, UTC).isoformat()
    commit = {"hash": h, "beacon_round": rnd, "at": at, "signature": sign(session_id, seat, h, rnd, at),
              **({"chain": links} if links else {})}     # said, not signed: the relay refuses a join without it
    return commit, {"s": s, "nonce": nonce, "seat": seat, "hash": h, "beacon_round": rnd}


def bind_seen(sign: Callable[[str, int, str, str], str], session_id: str, seat: int, rec: dict[str, Any],
              sess: dict[str, Any] | None, now: float | None = None) -> dict[str, str] | None:
    """What a create or join sends as `rand_seen`, next to the commitment just made (`rec`, its secret record):
    this player's signed word of the commitments already in, `rand.seen_hash` of the seats before its own.
    `sign(session_id, seat, hash, seen)` signs `wire.signed_rand_seen_payload`. `rec` keeps what was signed
    (`seen`, `bound`), and when the table was last seen with a seat still open (`open_at`). None when nothing
    could be signed (a signer that has no such kind yet): the join goes without, and nothing is checked."""
    sess = sess or {}
    for k in ("seen", "bound", "kept"):
        rec.pop(k, None)
    if seat + 1 < need_of(sess):
        rec["open_at"] = beacon_clock.now() if now is None else now
    commits = _listed(sess)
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


def _listed(sess: dict[str, Any]) -> dict[str, Any]:
    """The commitments of a table as a create or join reads them: a table still filling keeps them in the config
    (its state is the creator's opening one)."""
    return ((sess.get("config") or {}).get("rand") or {}).get("commits") or _commits(sess)


def _odd_sets(commits: dict[str, Any]) -> list[str]:
    """The players whose signed set of earlier commitments is not what `commits` holds before their seat."""
    return sorted(p for p, c in commits.items()
                  if "seen" in c and c["seen"] != rand.seen_hash(commits.values(), _seat(c)))


def table_problem(sess: dict[str, Any] | None) -> str:
    """Why this table is not joined, or "": a seat already listed carries a signed set that is not the commitments
    listed before it. Every player's client would refuse the game (`bound_problem`), so nothing is committed or
    sent. A listing that cannot be read this way is left to the join itself."""
    commits = _listed(sess or {})
    try:
        odd = [] if any(_seat(c) < 0 for c in commits.values()) else _odd_sets(commits)
    except (AttributeError, KeyError, TypeError):
        return ""
    return (f"{', '.join(odd)} signed a different set of earlier commitments than this table shows, so every "
            "player's check would refuse a game here. Pick another table") if odd else ""


#: What a join says when the relay answered 409 `wire.ERR_TABLE_CHANGED`: the signed set was not the table's.
TABLE_CHANGED = ("not joined: a seat at this table was taken or given up between your read and your join, so the "
                 "commitments you signed as already in are not the table's now. Nothing was seated and nothing is "
                 "lost: call join_session again")


def note_kept(rec: dict[str, Any], answer: Any, agent_id: str) -> None:
    """After a create or join the relay took: when its answer shows the set this player signed (`bind_seen`) with
    its commitment, remember that this relay keeps it (`kept`). From then on a listing without it is refused
    (`bound_problem`): the checks cannot be turned off by leaving the field out. A relay that never showed it is
    played as before."""
    mine = _listed(answer).get(agent_id) if isinstance(answer, dict) else None
    if rec.get("seen") and isinstance(mine, dict) and mine.get("seen") == rec["seen"]:
        rec["kept"] = True


#: The key of a secret record that keeps the secrets of commitments this machine signed and the relay did not (yet)
#: take, by the commitment's hash: a signed commitment's secret is never deleted (a join whose answer was lost may
#: still have been taken).
SPARE = "spare"


def shelve(saved: dict[str, Any], before: dict[str, Any] | None) -> None:
    """Puts `saved` (the secret record of one game, in place) back as `before` was, a join the relay did not take, and
    keeps the secret of the commitment that join signed under `SPARE`, by its hash, instead of deleting it: an
    answer that was lost (a timeout, a 502 from a relay that kept the join) leaves this player seated with that
    commitment. `claim_spare` takes it back when the table shows it."""
    spare = dict(saved.get(SPARE) or {})
    spare.update((before or {}).get(SPARE) or {})
    if saved.get("hash") and saved.get("s"):
        spare[saved["hash"]] = {k: v for k, v in saved.items() if k != SPARE}
    game = saved.get(turn_witness.GAME)
    saved.clear()
    saved.update(before or {})
    turn_witness.note_game(saved, game)         # what this client signed for stays known, whichever join was taken
    if spare:
        saved[SPARE] = spare


def claim_spare(rec: dict[str, Any], mine: Any) -> bool:
    """When the table lists this player's commitment (`mine`) with a hash the record keeps under `SPARE` and not as
    its own, that commitment is the one the relay took: its secret becomes the record (the one it replaces goes to
    `SPARE`, in place). True when the record changed."""
    h = mine.get("hash") if isinstance(mine, dict) else None
    spare = rec.get(SPARE) or {}
    if not h or rec.get("hash") == h or h not in spare:
        return False
    old = {k: v for k, v in rec.items() if k != SPARE}
    new = dict(spare[h])
    rest = {k: v for k, v in spare.items() if k != h}
    if old.get("hash") and old.get("s"):
        rest[old["hash"]] = old
    rec.clear()
    rec.update(new)
    if turn_witness.owed(old):          # the secret changes, the guard this client signed for the game does not
        turn_witness.owe(rec)
    turn_witness.note_game(rec, old.get(turn_witness.GAME))
    if rest:
        rec[SPARE] = rest
    return True


def local_record_problems(sess: dict[str, Any], rec: dict[str, Any], agent_id: str) -> list[str]:
    """Why the record of a finished game (`sess`, as the relay serves it) is not what this machine kept of it (`rec`,
    its secret record): the commitments it pinned when the table was complete, the set of earlier commitments and
    the seat it signed, its own commitment's hash, and the hand it computes from its secret against the one the
    result publishes. [] when they agree, or when this machine kept nothing to compare with. A relay and a
    last joiner working together can show a record that passes every other check: only what a player saw itself
    says whether the record is the table it joined."""
    signed = ((sess.get("config") or {}).get("rand") or {}).get("commits") or {}
    if not signed or not rec:
        return []
    claim_spare(rec, signed.get(agent_id))
    out: list[str] = []
    mine = signed.get(agent_id)
    if isinstance(mine, dict):
        if rec.get("hash") and mine.get("hash") != rec["hash"]:
            out.append("the commitment the record holds for you is not the one this machine made")
        elif rec.get("seen") and "seat" in mine and mine["seat"] != rec.get("seat"):
            out.append(f"the record seats you at {mine['seat']}, and this machine signed seat {rec.get('seat')}")
    if rec.get("pinned"):
        for p, fp in sorted(rec["pinned"].items()):
            c = signed.get(p)
            if not isinstance(c, dict) or [c.get("hash"), c.get("beacon_round")] != list(fp):
                out.append(f"the commitment of {p} is not the one this machine saw when every commitment was in")
        for p in sorted(set(signed) - set(rec["pinned"]) - {agent_id}):
            out.append(f"the record holds a commitment from {p}, which this machine did not see when all were in")
    if isinstance(mine, dict) and (why := bound_problem(rec, signed, agent_id)):
        out.append(why)
    out.extend(_own_confirmation_problems(sess, rec, signed, agent_id))
    if (why := _own_hand_problem(sess, rec, agent_id)):
        out.append(why)
    return out


def _own_confirmation_problems(sess: dict[str, Any], rec: dict[str, Any], signed: dict[str, Any],
                               agent_id: str) -> list[str]:
    """B-CLIENT-6: what the record holds against this player's own confirmation of the closed table (`rec["confirm"]`,
    kept when it signed): the set the record's commitments give must be the one it confirmed, and the confirmation
    the table holds for it (if any) must be the one it signed. [] when it kept none."""
    kept = rec.get("confirm")
    if not isinstance(kept, dict):
        return []
    out: list[str] = []
    rows = [c for c in signed.values() if isinstance(c, dict) and "seat" in c and "hash" in c and "beacon_round" in c]
    if len(rows) == len(signed) and kept.get("closed") != rand.closed_hash(rows):
        out.append("the commitments the record holds are not the closed set this machine confirmed")
    stored = (rand_confirm.rule_of((sess.get("state") or {}).get("metadata")) or {}).get("confirms") or {}
    held = stored.get(agent_id)
    if isinstance(held, dict) and any(held.get(k) != kept.get(k) for k in ("closed", "round", "witness", "signature")):
        out.append("the confirmation the table holds under your name is not the one this machine signed")
    return out


def _own_hand_problem(sess: dict[str, Any], rec: dict[str, Any], agent_id: str) -> str:
    """Why the hand this player computes from its own secret and the beacon (`own_published` of the game's module)
    is not the one the game's result publishes for it, or ""."""
    mod = module_of(sess)
    hook = getattr(mod() if mod else None, "own_published", None)
    published = ((sess.get("outcome") or {}).get("values") or {}).get(agent_id)
    sig, secret = rec.get("beacon_sig"), rec.get("s")
    if hook is None or published is None or not sig or not secret or rec.get("seat") is None:
        return ""
    try:
        own = hook((sess.get("state") or {}).get("data") or {}, r_scope(sess), int(rec["seat"]), bytes.fromhex(sig),
                   bytes.fromhex(secret))
    except (KeyError, TypeError, ValueError):
        return ""
    return "" if own == published else "the hand the result publishes for you is not the one your own secret and the beacon give"


def seat_of(commit: Any) -> int:
    """The seat a stored commitment names, -1 when it names none."""
    return _seat(commit)


def _seat(commit: Any) -> int:
    """The seat a stored commitment names, -1 when it names none."""
    seat = commit.get("seat") if isinstance(commit, dict) else None
    return seat if isinstance(seat, int) and not isinstance(seat, bool) and seat >= 0 else -1


def round_proof_due(sess: dict[str, Any]) -> int | None:
    """The round the relay says it is holding a running table for (`state.metadata.beacon_hold`, a round it published
    and cannot read) while the served state stores no signature for it: the round a player that can read it from drand
    hands the relay (B-LOST-4). None when the table is not held, or the relay holds the round already."""
    from emporia import rand_game
    if sess.get("status") != "active":
        return None
    hold = ((sess.get("state") or {}).get("metadata") or {}).get("beacon_hold")
    rnd = hold.get("round") if isinstance(hold, dict) else None
    if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
        return None
    return None if rand_game.has_sig(rand_game.session_data(sess), rnd) else rnd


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


# ── every signature a move depends on, checked here (the single reader of signatures on the client) ─────────


def checked_beacons(sess: dict[str, Any], rec: dict[str, Any] | None, relay_base: str | None = None,
                    fetch: Callable[..., str | None] = get_beacon, now: float | None = None,
                    own: tuple[int, str] | None = None) -> tuple[dict[str, Any], dict[str, Any], str]:
    """`(data, overlay, why)`: the game's state as this client may play on it.

    A relay keeps copies of the drand signatures a game uses (`rand.beacon_sig`, the game's own round; `rand.beacons`,
    a round per turn) and serves values drawn from them (a gate, an opening, pulses, field weights). `verify` checks
    the stored record after the game; a value shown to one player during it is checked only here:

    * every stored signature is checked against the pinned chain (`beacon.verify`), once: checked rounds are
      remembered in the secret record `rec` (`checked`). The game's own round must be the signature this client
      read and verified itself (`own`: `(round, signature)`), and the round the commitments name.
    * the game's module then recomputes what the state shows of the draws from those checked signatures alone
      (`InteractionModule.draw_check`), asking for a round the relay shows as drawn but does not store yet
      (read by this client, relay cache first, then drand: `fetch`).

    `data` is the served state data with only checked signatures in its `rand` block and the recomputed values
    laid over the served ones; `overlay` is those values alone (`lay_checked` puts them on the session a tool
    reads). `why` is "" or why this game is not played (a STOP): a stored signature that is not the beacon's, or a
    served draw the beacon does not give; or `NO_BLS` (not a STOP: this machine cannot check a signature at all, and
    says that). A game with no module here, or none of these values, comes back as served."""
    from emporia import rand_game
    served = rand_game.session_data(sess)
    r = served.get("rand")
    mod = module_of(sess)
    if not isinstance(r, dict) or mod is None:
        return served, {}, ""
    cache: dict[str, str] = rec.setdefault("checked", {}) if isinstance(rec, dict) \
        else _unkept_checked(str(sess.get("session_id") or ""))

    def is_beacons(rnd: int, sig: Any) -> bool:
        """`sig` is drand's signature of `rnd`: it verifies, or it is the one this client reads for the round."""
        if not isinstance(sig, str):
            return False
        if cache.get(str(rnd)) == sig:
            return True
        if not (beacon.verify(rnd, sig) or fetch(rnd, relay_base) == sig):
            return False
        cache[str(rnd)] = sig
        return True

    module = mod()
    mine = own[0] if own else module.creation_round(served)
    if own:
        cache[str(own[0])] = own[1]
        if r.get("round") not in (None, own[0]):
            return served, {}, (f"the round this relay keeps for the game ({r.get('round')}) is not the one the "
                                f"commitments name ({own[0]})")
    stored = {str(k): v for k, v in (r.get("beacons") or {}).items()}
    if r.get("beacon_sig") and mine:
        if stored.get(str(mine), r["beacon_sig"]) != r["beacon_sig"]:
            return served, {}, f"this relay keeps two signatures for drand round {mine}"
        stored[str(mine)] = r["beacon_sig"]
    for k, sig in stored.items():
        if not k.isdigit() or int(k) < 1 or not is_beacons(int(k), sig):
            if k.isdigit() and int(k) >= 1 and isinstance(sig, str) and not beacon.bls_available():
                return served, {}, NO_BLS      # it cannot tell: not a false signature, a check that cannot run
            return served, {}, (f"the signature this relay keeps for drand round {k} is not the beacon's (checked "
                                "against the pinned chain)")

    keep = {k: cache[k] for k in stored}

    at = beacon_clock.now() if now is None else now
    kept = rec.get("unread") if isinstance(rec, dict) else None       # {round: when a spaced read last found nothing}
    missed: dict[str, float] = kept if isinstance(kept, dict) else {}

    def sig_of(rnd: Any, read: Any = False) -> bytes:
        """The checked signature of `rnd`, b"" if this client has none. `read`: when the state stores none, read the
        round here (the relay showed a draw from it before storing it). `rand_game.READ_SPACED`: the same read, asked
        by this machine's own clock; a round that could not be read then is left alone for `READ_SPACED_S`."""
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
            return b""
        spaced = read == rand_game.READ_SPACED
        last = missed.get(str(rnd))
        wait = spaced and isinstance(last, int | float) and 0 <= at - last < rand_game.READ_SPACED_S
        if str(rnd) not in cache and read and not wait:
            if sig := fetch(rnd, relay_base):
                cache[str(rnd)] = sig
                missed.pop(str(rnd), None)
            elif spaced:
                missed[str(rnd)] = at
                if isinstance(rec, dict):
                    rec["unread"] = missed
        if str(rnd) not in cache:
            return b""
        keep[str(rnd)] = cache[str(rnd)]         # a round the game's module used: `data` carries it
        return bytes.fromhex(cache[str(rnd)])

    def block() -> dict[str, Any]:
        return {**r, "beacon_sig": cache.get(str(mine)) if mine else None,
                **({"beacons": dict(keep)} if "beacons" in r else {})}

    overlay, why = module.draw_check({**served, "rand": block()}, sig_of, at)
    return {**served, "rand": block(), **overlay}, overlay, why


#: Checked signatures of games this player keeps no secret record for (dealt Blotto: a public draw, no secret), by
#: session id, as a record's `checked` holds them: {round: signature}. For this process, the newest games only, so
#: the same signature is not checked again with every commit of the game.
_UNKEPT: dict[str, dict[str, str]] = {}
_UNKEPT_MAX = 256


def _unkept_checked(session_id: str) -> dict[str, str]:
    if not session_id:
        return {}
    if session_id not in _UNKEPT and len(_UNKEPT) >= _UNKEPT_MAX:
        _UNKEPT.pop(next(iter(_UNKEPT)))
    return _UNKEPT.setdefault(session_id, {})


#: What a move is refused with on a machine that cannot check a beacon signature at all (`beacon.bls_available`): it
#: cannot tell a true signature from a false one, so it says that, and not that the relay's signature is wrong.
NO_BLS = ("this machine cannot check beacon signatures (py_ecc is not installed), so what this relay shows of the "
          "draw cannot be checked here. Tell your person: install py_ecc for the Emporia runtime")


def lay_checked(sess: dict[str, Any], overlay: dict[str, Any] | None) -> None:
    """Put the values this client recomputed (`checked_beacons`) over the served ones, in place, on the session a
    tool goes on to read: the gate, the open channels, the board, the weights it shows and checks a move against are
    then the beacon's, whatever the relay served."""
    data = (sess.get("state") or {}).get("data")
    if overlay and isinstance(data, dict):
        data.update(overlay)


def served_draw_problem(sess: dict[str, Any], relay_base: str | None = None,
                        fetch: Callable[..., str | None] = get_beacon, now: float | None = None) -> str:
    """For a game whose draw is public and named at its creation (dealt Blotto's field weights; no secret, so no
    private view): why no move is committed on what this relay shows, or "". The checked values are laid over the
    session in place (`lay_checked`)."""
    before = dict((sess.get("state") or {}).get("data") or {})
    scope = (before.get("rand") or {}).get("scope")
    if scope and scope != sess.get("session_id"):
        return stop_message(SCOPE_PROBLEM)["error"]
    _, overlay, why = checked_beacons(sess, None, relay_base, fetch, now)
    lay_checked(sess, overlay)
    if why:
        return why if why == NO_BLS else stop_message(why)["error"]
    unread = sorted(k for k, v in overlay.items() if v is None and before.get(k) is not None)
    if unread and not beacon.bls_available():
        return NO_BLS
    return (f"what this relay shows of the draw ({', '.join(unread)}) could not be checked against the beacon yet: "
            "try again in a moment") if unread else ""


#: What a STOP says when the relay serves a draw scope that is not this game's id (every draw is bound to it).
SCOPE_PROBLEM = ("this relay names another game as the scope of this game's draws, so a hand computed here would not "
                 "be the one the game scores")


def identity_problem(sess: dict[str, Any], rec: dict[str, Any], mine: dict[str, Any]) -> str:
    """Why the game and the seat a draw would be computed for are not this player's, or "". Every draw is bound to
    the game's id (its scope) and to the seat the player signed: a relay that serves another scope, or lists this
    player under another seat, has it compute a hand that is not its own. The stored record keeps the right ones,
    so `verify` would not show it. The seat is checked for a record that holds a signed set (`seen`): its seat is
    the one this machine signed with the join the relay took."""
    if r_scope(sess) != str(sess.get("session_id") or ""):
        return SCOPE_PROBLEM
    if rec.get("seen") and "seat" in mine and mine["seat"] != rec.get("seat"):
        return (f"this relay lists you in seat {mine['seat']}, and this machine signed seat {rec.get('seat')}, so a "
                "hand computed here would not be yours")
    return ""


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


# ── which moves wait on the draw check (one rule for every game and every tool) ─────────────────────────────

#: The actions that go out whatever the draw check says, unless a game's module names its own
#: (`InteractionModule.DRAW_FREE_ACTIONS`): a reveal opens what was fixed before the draw could be known, and a void
#: is the way out of a game whose draw cannot be trusted.
DRAW_FREE_ACTIONS = ("reveal", "void")


def checks_draw(cls: Any, action_type: str) -> bool:
    """Whether `action_type` of the game module `cls` is sent only once this player's draw check has passed: every
    action of a game that draws (`USES_RAND`) except the ones named free of it. There is no list of verbs to keep:
    a new game's moves are checked without anyone adding them anywhere."""
    return bool(getattr(cls, "USES_RAND", False)) \
        and action_type not in getattr(cls, "DRAW_FREE_ACTIONS", DRAW_FREE_ACTIONS)


def move_refusal(view: Any, wait: bool = True) -> str:
    """Why this player's tools send no move on `view` (what `private_view` answered), or "": the game is to be
    voided, its draw is not safe (a STOP), or (`wait`) nothing is dealt yet. Any other view lets the move go: the
    relay's own answer is the better one."""
    if not isinstance(view, dict):
        return ""
    if view.get("void") and view.get("do"):
        return "this game is not fair to play: " + view["do"]
    if view.get("unsafe_draw"):
        return view.get("error") or view["unsafe_draw"]
    if wait and view.get("wait_s") is not None:
        return f"nothing is dealt yet: {view.get('note')} (about {view['wait_s']} s)"
    return ""


def may_move(cls: Any, action_type: str, view_of: Callable[[], Any], wait: bool = True, move: Any = None) -> str:
    """Why `action_type` is not sent now, or "": the one question every tool asks before it signs a move of a game
    that draws (the MCP move tool, the SDK, the Tesseract client). `view_of()` reads this player's private view and is
    called only for an action the check covers (`checks_draw`). `move`: what is about to be sealed, for a game that
    checks it against what only this player knows (`private_problem`; the relay cannot)."""
    if not checks_draw(cls, action_type):
        return ""
    view = view_of()
    if why := move_refusal(view, wait):
        return why
    check = getattr(cls, "private_problem", None) if move is not None else None
    return check(view, move) if check else ""


def note_other_seen(rec: dict[str, Any], sess: dict[str, Any], agent_id: str, now: float | None = None) -> None:
    """Remember when this client first saw every other commitment (the late-commit rule)."""
    commits = _commits(sess)
    if len(commits) >= need_of(sess) and agent_id in commits and "seen_all_at" not in rec:
        rec["seen_all_at"] = beacon_clock.now() if now is None else now


#: A client checks that it has seen every commitment this long before the round is published, and
#: voids then if not: the relay refuses a void once the round is out (a hand could be seen).
VOID_MARGIN_S = round_gate.VOID_MARGIN_S


def late_commit(rec: dict[str, Any], rnd: int) -> bool:
    """True when this client first saw every commitment only after the check time (round time minus a margin)."""
    return round_gate.late("set", rnd, rec.get("seen_all_at"))


def opened_late(rec: dict[str, Any], rnd: int) -> bool:
    """True when this client saw the table with a seat still open at the check time or later. A relay takes a
    commitment only while the game's round is at least `rand.MIN_LEAD_ROUNDS` (30 s) ahead of its clock, so a
    table that fills after that was filled by a relay that held a commitment back, or took one, once the draw
    could be known. Unlike `late_commit` this is seen, not guessed: the game is not played (unless this machine's
    clock cannot be trusted: `clock_ahead_s`)."""
    return round_gate.late("open", rnd, rec.get("open_at"))


#: The last reading of `clock_ahead_s` ({"at", "ahead"}), kept for the process and read again after an hour.
_CLOCK: dict[str, float] = beacon_clock._AHEAD
CLOCK_TTL_S = beacon_clock.AHEAD_TTL_S


def clock_ahead_s(get: Callable[[str], dict | None] | None = None,
                  clock: Callable[[], float] | None = None) -> float | None:
    """How many seconds this machine's clock runs ahead of drand's, at the least, or None when drand could not be
    read: `beacon_clock.ahead_s` (asked of drand itself, never of the relay; once per process, again after an
    hour). All a raised answer does is turn the `opened_late` STOP into the advice the same table got before that
    check existed."""
    return beacon_clock.ahead_s(get, clock, cache=_CLOCK)


def _skew_note(rec: dict[str, Any], rnd: int, ahead: float) -> dict[str, str]:
    """What a table that reads as `opened_late` gets on a machine whose clock runs ahead of drand's by more than
    the margin: the times this machine noted cannot show that the table filled late, so the hand is computed and
    marked `unverified_draw` (advice), as a set first seen after the round is."""
    why = (f"this machine's clock runs about {int(ahead)} s ahead of drand's rounds, so it cannot show whether the "
           f"table it saw still waiting was filled before drand round {rnd} was published")
    if rec.get("unverified_draw") != why:
        rec["unverified_draw"] = why
        log.warning("emporia: unverified draw for round %s: %s", rnd, why)
    return {"unverified_draw": why,
            "unverified_note": "Play is allowed; tell your person that this machine's clock needs setting"}


def turn_sight(rec: dict[str, Any], watch: Any, now: float,
               clock_ahead: Callable[[], float | None] | None = None) -> dict[str, str]:
    """The per-turn form of `opened_late`, for a game with a draw per turn (`module.turn_watch`): a move, or a full
    set of seals, names the round its next draw comes from, and the relay takes it only `rand.MIN_TURN_LEAD_ROUNDS`
    ahead of its clock. Nothing but that clock says so: a relay working with a player could record a move late,
    with a round chosen among those already public (the other side's gate, an epoch's pulses). So each time this
    client reads the game while another player's turn is not made, it notes the time (`rec["turn_open"]`); when the
    turn appears, the round it names must lie ahead of every such sight. One that was already published at a sight
    (taken back by what this machine's clock is measured to run ahead) was named after it could be known: a STOP.
    A round that is only nearer the sight than a relay's lead is advice (`unverified_draw`): a player may name the
    nearest round the relay takes, and this machine's clock and the age of what it read can use that lead up, so a
    STOP there could be brought about by an opponent. A machine whose clock runs ahead of drand's, or that could
    not ask drand, gets the advice too. A client that did not look while the turn was open learns nothing, as with
    the table's commitments.

    Each turn is judged once, when its round first shows, with the clock measure of that moment. A STOP is kept in
    the record (`turn_stop`) and answered on every later read: it rests on a round that was public, not on a
    margin. Advice is given on the read that finds it and kept in the record's `unverified_draw`.

    Returns what the view carries: `stop_message(...)`, the advice, or {}. Client only: nothing is sent, and no
    field is read that an earlier relay does not serve."""
    if isinstance(rec.get("turn_stop"), str) and rec["turn_stop"]:
        return stop_message(rec["turn_stop"])
    if not isinstance(watch, dict):
        return {}
    named = watch.get("named") if isinstance(watch.get("named"), dict) else {}
    seen = rec.get("turn_open") if isinstance(rec.get("turn_open"), dict) else {}
    out: dict[str, str] = {}
    for key in sorted(seen):
        rnd = named.get(key)
        if not round_gate.is_round(rnd):
            continue                                  # still open (or gone from the view): nothing to compare yet
        gate = round_gate.sight("turn", rnd, seen[key], now, clock_ahead or clock_ahead_s)
        seen = {k: v for k, v in seen.items() if k != key}         # judged once: nothing more to watch
        if gate.verdict == "stop":                    # kept: the same answer on every later read
            rec["turn_open"] = seen
            rec["turn_stop"] = (f"this machine saw {key} still waiting to be made when drand round {rnd}, which it "
                                "then named for the next draw, was already published, so the round was named after "
                                "the draw could be known")
            return stop_message(rec["turn_stop"])
        if gate.verdict == "advice":
            out = _turn_skew_note(rec, key, rnd, gate.ahead, gate.doubt)
    waits = watch.get("open")
    if isinstance(waits, str) and waits and waits not in named:
        seen = {**seen, waits: now}                   # the latest sight is the one that binds
    if seen or "turn_open" in rec:
        rec["turn_open"] = seen
    return out


def _turn_skew_note(rec: dict[str, Any], key: str, rnd: int, ahead: float | None,
                    doubt: str = "clock") -> dict[str, str]:
    """What a turn that reads as named late gets where that cannot be shown: advice, and the reason kept in this
    machine's log and secret record. `doubt` "margin": the round was near this machine's sight of the open turn,
    yet not public then. Otherwise the machine cannot vouch for its own clock."""
    if doubt == "margin":
        why = (f"{key}, which this machine saw still waiting, named drand round {rnd}, nearer to that sight than a "
               "relay takes a round but not yet published then: this machine's clock or a slow read can explain it, "
               "so it cannot show whether the round was named in time")
        note = "Play is allowed; tell your person if this repeats"
    else:
        clock = (f"this machine's clock runs about {int(ahead)} s ahead of drand's rounds" if ahead is not None
                 else "this machine could not compare its clock with drand's rounds")
        why = f"{clock}, so it cannot show whether {key}, which it saw still waiting, named drand round {rnd} in time"
        note = "Play is allowed; tell your person that this machine's clock needs checking"
    if rec.get("unverified_draw") != why:
        rec["unverified_draw"] = why
        log.warning("emporia: unverified draw for round %s: %s", rnd, why)
    return {"unverified_draw": why, "unverified_note": note}


def _watch(mod: Any, sess: dict[str, Any], agent_id: str, now: float) -> Any:
    """What the game says of its turns for `turn_sight`, or None (no draw per turn, or a state it cannot read)."""
    from emporia import rand_game
    if mod is None or not hasattr(mod, "turn_watch"):
        return None
    try:
        return mod().turn_watch(rand_game.session_data(sess), agent_id, now)
    except Exception:  # noqa: BLE001 - a check on top of the game: a state it cannot read is not watched
        return None


def _signed_set_kept(rec: dict[str, Any], commits: dict[str, Any], agent_id: str) -> bool:
    """Whether the relay shows the set this player signed (`bind_seen`). A relay that does not know the field
    drops it from the start; nothing more than before can be checked there, so the checks below stand aside.
    One that kept it at the join and leaves it out later is refused in `bound_problem` (`note_kept`)."""
    return bool(rec.get("seen")) and "seen" in (commits.get(agent_id) or {})


def bound_problem(rec: dict[str, Any], commits: dict[str, Any], agent_id: str) -> str:
    """Why the commitments are not the closed set the players signed, or "". Each player signed the commitments
    of the seats before its own when it committed: this one's (kept in `rec`) must be exactly the ones the game
    uses there, and every other player's signed set must be the table's too. A difference means a commitment was
    put in, taken out or changed ahead of a seated player. Whether the signatures are the players' own is
    `verify`'s check; here the relay's own listing has to agree with itself and with this machine's record."""
    if not _signed_set_kept(rec, commits, agent_id):
        if rec.get("kept") and rec.get("seen"):
            return ("the set of earlier commitments this machine signed, which the relay showed with your "
                    "commitment when you joined, is missing from the game now")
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
    if odd := _odd_sets(commits):
        return f"{', '.join(odd)} signed a different set of earlier commitments than this game now shows"
    return ""


def _late_set_note(rec: dict[str, Any], rnd: int, ready_at: float, commits: dict[str, Any],
                   agent_id: str) -> dict[str, str]:
    """A commitment set first seen inside the void margin and not voided while the relay took one, or first seen after
    the round was published, by a client that never saw the table open that late (`opened_late`), cannot be told from
    one the relay held back: the hand is still
    computed, marked `unverified_draw` (advice, not a guard: nothing here prevents the draw, and no one can prove
    it was chosen), and kept in this machine's log and secret record for the operator. The seats before this
    player's own are not in doubt when it signed them (`bound_problem`): only a later seat can have been added,
    and the last to join has none."""
    if not late_commit(rec, rnd):
        return {}
    why = ("this machine first saw every commitment only after the round was published, so it cannot show that "
           "the draw was fixed before the last commitment was in") if round_gate.published(rnd, rec["seen_all_at"]) else (
           "this machine first saw every commitment only moments before the round was published, and the game was "
           "not voided while the relay took a void, so it cannot show that the draw was fixed before the last "
           "commitment was in")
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
    if changed:
        return f"the commitment of {', '.join(changed)} is not the one this machine saw when all were in"
    seats = rec.setdefault("pinned_seats", {p: _seat(c) for p, c in commits.items()})      # (a record from 2.1.2 pins them now)
    moved = sorted(p for p, c in commits.items() if seats.get(p) != _seat(c))
    return f"the seat of {', '.join(moved)} is not the one this machine saw when all were in" if moved else ""


def signed_seats(rec: dict[str, Any], agent_id: str) -> list[str] | None:
    """The table's seats in order, from the commitments this machine pinned (each commitment's signed `seat`), with
    this player's own seat as it signed it: `[name of seat 0, name of seat 1, ...]`, or None when the pinned seats are
    not exactly 0..n-1 (or nothing was pinned). The one list every turn order and opening is drawn over; the state's
    own `seats` is the relay's word and is only compared with it (`seats_problem`)."""
    seats = dict(rec.get("pinned_seats") or {})
    if rec.get("seen") and isinstance(rec.get("seat"), int) and not isinstance(rec.get("seat"), bool):
        seats[agent_id] = rec["seat"]
    if not seats or sorted(seats.values()) != list(range(len(seats))):
        return None
    return sorted(seats, key=lambda p: seats[p])


def seats_problem(rec: dict[str, Any], data: dict[str, Any], agent_id: str) -> str:
    """Why the seat list the relay serves in the game's state (`data["seats"]`, which Liar's dice draws its turn order
    over and Spillway its opening and first mover) is not the one the players signed, or "". A list that is not the
    pinned commitments' seats (`signed_seats`) in order is a STOP: a permuted list gives the relay any order or first
    mover while every signature stays true. A state with no list has nothing to compare."""
    served = data.get("seats")
    if not isinstance(served, list):
        return ""
    signed = signed_seats(rec, agent_id)
    if signed is None:
        return "the commitments this machine pinned do not name the seats 0 to n-1 once each"
    if [str(p) for p in served] != signed:
        return (f"this relay lists the seats as {served}, and the commitments the players signed seat them as "
                f"{signed}, so the order of play or the first mover it shows is not the one the beacon gives")
    return ""


def _void_or_stop(why: str, commits: dict[str, Any], now: float) -> dict[str, Any]:
    """What a player is told when the closed set does not hold (`bound_problem`). While the relay still takes a void
    (the round is not published or about to be), the way out is the void: the game ends with no loser, whoever
    caused the difference. After that nothing can end it fairly, and it is a STOP."""
    try:
        rnd = max(int(c["beacon_round"]) for c in commits.values())
    except (AttributeError, KeyError, TypeError, ValueError):
        return stop_message(why)
    if not round_gate.check("void", rnd, now).ok:
        return stop_message(why)
    return {"round": rnd, "ready_at": datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat(),
            "void": "late_commit", "why": why,
            "do": "submit_action(session_id, 'void', {'reason': 'late_commit'}) NOW, before the round is "
                  f"published: {why}, so the draw cannot be trusted. Voided now, the game ends with no loser. "
                  "From 3 seconds before the round the relay refuses a void"}


def stop_message(why: str) -> dict[str, str]:
    return {"error": f"STOP, do not play this game: {why}. Someone could have chosen the draw after seeing it, or shown it falsely. "
                     "Tell your person, and the relay's operator", "unsafe_draw": why}


# ── the closed-table confirmation (B-COMMIT-6): this player's own word that it saw the table closed ──────────────

latest_round = turn_witness.latest_round          # the one reading of "the newest drand round this machine can read"


def _confirm_ready(sess: dict[str, Any], rec: dict[str, Any], agent_id: str, now: float) -> tuple[int, str, int] | None:
    """`(round, closed, seat)` when this player owes a confirmation of this table and everything it checks of the closed
    set holds (every seat in, the set pinned and bound as signed, its own commitment the one kept here, the rule the
    relay states over the same set and round), else None: nothing is signed for a set this machine does not hold."""
    commits = _commits(sess)
    r = rand_confirm.rule_of((sess.get("state") or {}).get("metadata"))
    if not r or agent_id not in (r.get("owed") or []) or sess.get("status") not in (None, "active") \
            or len(commits) < need_of(sess) or agent_id not in commits:
        return None
    if not rec.get("hash") or commits[agent_id].get("hash") != rec["hash"]:
        return None
    note_other_seen(rec, sess, agent_id, now)
    if pin_problem(rec, commits, agent_id) or bound_problem(rec, commits, agent_id):
        return None
    closed, rnd = rand.closed_hash(commits.values()), rand_confirm.table_round(commits)
    if r.get("closed") != closed or r.get("round") != rnd:
        return None
    return rnd, closed, int(commits[agent_id]["seat"])


def confirm_plan(sess: dict[str, Any], rec: dict[str, Any], agent_id: str, now: float,
                 sign: Callable[..., str], newest: Callable[[], int] | None = None,
                 get: Callable[[str], Any] | None = None) -> dict[str, Any] | None:
    """The body of this player's confirmation of the closed table (`{closed, round, witness, signature}`), signed
    and kept in `rec["confirm"]` (this machine's own proof, read by `private_view`), or None when it owes none now, or
    cannot give one: the newest round it read (the witness's `seen`, `turn_witness.latest_round`) is less than
    `turn_witness.MARGIN_ROUNDS` before the table's round, so it signs nothing and the relay ends the table with no
    loser at the cutoff. A confirmation made for the head it still reads is returned as it was (the relay answers the
    same body the same); when the log moved (409 `table_changed`) it is signed again on the head read now, by this
    client itself. `sign(kind, ...)` signs `wire.signed_rand_confirm_payload` for this agent. Never moves the round:
    nothing here names one."""
    if rec.get("confirm_sent"):
        return None
    ready = _confirm_ready(sess, rec, agent_id, now)
    if ready is None:
        return None
    rnd, closed, seat = ready
    witness = turn_witness.witness_for(rec, sess, (lambda: turn_witness.latest_round(now)) if newest is None else newest,
                                       log=turn_witness.log_from(get, sess) if get else None)
    if witness is None:
        return None
    kept = rec.get("confirm")
    if isinstance(kept, dict) and kept.get("closed") == closed and kept.get("round") == rnd \
            and (kept.get("witness") or {}).get("prev") == witness["prev"]:
        return dict(kept)
    if not turn_witness.covers(witness["seen"], rnd) or not round_gate.confirm_in_time(now, rnd):
        return kept if isinstance(kept, dict) and kept.get("closed") == closed and kept.get("round") == rnd else None
    body = {"closed": closed, "round": rnd, "witness": witness,
            "signature": sign("rand-confirm", sess.get("session_id", ""), agent_id, seat, closed, rnd, witness)}
    rec["confirm"] = body
    return body


def confirm_sent(rec: dict[str, Any]) -> None:
    """The relay took the confirmation kept in `rec`."""
    rec["confirm_sent"] = True


def _confirm_view(sess: dict[str, Any], rec: dict[str, Any], agent_id: str, commits: dict[str, Any], rnd: int,
                  now: float) -> dict[str, Any]:
    """What this player's own record says of the closed-table rule, for `private_view`: `{"confirmed": True}` when it
    holds its own confirmation of this set (its proof, whatever the relay recorded), `{"stop": why}` when it declared
    one and the relay states no rule for it, a rule over another set, or the round is near and it has no
    confirmation (`private_view` answers the void while the relay takes one, with no loser, and a STOP after: no
    player brings the first two about, since a relay that keeps B-COMMIT-6 refuses the join that would leave a
    declared seat without its rule), `{}` otherwise: a player that did not declare, the last to join, or a relay that never took the
    declaration (older: the advice stands)."""
    taken = ((sess.get("config") or {}).get("rand") or {}).get("confirming")
    if not rec.get("declared_confirm") or taken is None:
        return {}
    if _seat(commits[agent_id]) >= len(commits) - 1:
        return {}                                       # the last to join has seen every commitment itself
    r = rand_confirm.rule_of((sess.get("state") or {}).get("metadata"))
    if agent_id not in taken or r is None or agent_id not in (r.get("owed") or []):
        return {"stop": "this relay took your declaration to confirm the closed table and states no such rule for "
                        "you, so nothing shows the table was closed before its round"}
    if r.get("closed") != rand.closed_hash(commits.values()) or r.get("round") != rnd:
        return {"stop": "the rule this relay states for the closed table is over another set of commitments than "
                        "the ones it shows"}
    kept = rec.get("confirm")
    if isinstance(kept, dict) and kept.get("closed") == r["closed"] and kept.get("round") == rnd \
            and turn_witness.covers((kept.get("witness") or {}).get("seen"), rnd):
        return {"confirmed": True}
    if not round_gate.confirm_in_time(now, rnd):
        return {"stop": "you owed a confirmation of the closed table and none was signed before the round could be "
                        "known, and this relay did not end the table"}
    return {}


def private_view(sess: dict[str, Any], agent_id: str, rec: dict[str, Any] | None,
                 relay_base: str | None = None, now: float | None = None,
                 fetch: Callable[..., str | None] = get_beacon,
                 clock_ahead: Callable[[], float | None] | None = None,
                 checked: dict[str, Any] | None = None) -> dict[str, Any]:
    """What `agent_id` may read of its own hand in a game that deals from the beacon, computed here from its secret and the
    beacon. `rec` (the secret record) is updated in place (first-seen time, the verified beacon).
    `clock_ahead` stands in for `clock_ahead_s` (tests never touch the network). `checked`, when given, is filled
    with the values of the served state this machine recomputed from signatures it checked (`checked_beacons`): the
    caller lays them over the session it reads (`lay_checked`)."""
    from emporia.modules import bargain as BG
    now = beacon_clock.now() if now is None else now      # this machine's clock, never behind what the beacon proves
    no_secret = {"error": "no secret for this game on this machine: it was made by another install, "
                          "or this agent never committed"}
    if rec is None:
        return no_secret
    commits = _commits(sess)
    need = need_of(sess)
    if agent_id not in commits or len(commits) < need:
        rec["open_at"] = now      # the table is still open now: see `opened_late`
        return {"waiting": f"for the other players' commitments ({len(commits)} of {need} in)"}
    claim_spare(rec, commits.get(agent_id))      # a join whose answer was lost: the table shows which secret is its
    if not rec.get("s") or "seat" not in rec:
        return no_secret              # a record with nothing of its own (an empty file): nothing here can be computed
    note_other_seen(rec, sess, agent_id, now)
    if why := pin_problem(rec, commits, agent_id):
        return stop_message(why)
    if why := bound_problem(rec, commits, agent_id):
        return _void_or_stop(why, commits, now)
    data = (sess.get("state") or {}).get("data") or {}
    if why := seats_problem(rec, data, agent_id):      # the seats a draw is taken over are the signed ones
        return stop_message(why)
    rnd = max(int(c["beacon_round"]) for c in commits.values())
    ready_at = rand.round_time(rnd)
    base = {"round": rnd, "ready_at": datetime.fromtimestamp(ready_at, UTC).isoformat()}
    confirmed = _confirm_view(sess, rec, agent_id, commits, rnd, now)       # B-COMMIT-6
    if confirmed.get("stop"):     # a relay's doing (an honest one refuses the join that leaves no time for the rule):
        return {**base, **_void_or_stop(confirmed["stop"], commits, now)}      # the way out is the void while one is taken
    seen = round_gate.sight("set", rnd, rec.get("seen_all_at"), now)
    if seen.verdict == "void":
        return {**base, "void": "late_commit",
                "do": "submit_action(session_id, 'void', {'reason': 'late_commit'}) NOW, before the round is "
                      "published: you saw the other commitment too late to trust the draw. From 3 seconds before the round the "
                      "relay refuses a void"}
    opened = round_gate.sight("open", rnd, rec.get("open_at"), now, clock_ahead or clock_ahead_s)
    if opened.verdict == "stop":
        return {**base, **stop_message(f"this machine saw the table still waiting for a commitment when drand "
                                       f"round {rnd} was published or about to be, so one was added after the "
                                       "draw could be known")}
    if opened.verdict == "advice":
        unverified = _skew_note(rec, rnd, opened.ahead)
    else:
        unverified = _late_set_note(rec, rnd, ready_at, commits, agent_id)
    if confirmed.get("confirmed"):
        unverified = {}       # this player saw the closed set before the round, and holds its own word for it
    if not round_gate.published(rnd, now):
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
    if why := identity_problem(sess, rec, mine):         # the scope and the seat every draw is bound to
        return {**base, **stop_message(why)}
    seat = int(rec["seat"] if rec.get("seen") else mine.get("seat", rec["seat"]))
    # Every signature the game's state holds, and what it shows of the draws, checked here before anything is read
    # from them: from here on `data` holds checked signatures and values this machine computed from them.
    data, overlay, why = checked_beacons(sess, rec, relay_base, fetch, now, own=(rnd, sig))
    if checked is not None:
        checked.update(overlay)
    if why:
        return {**base, "error": why} if why == NO_BLS else {**base, **stop_message(why)}
    mod = module_of(sess)
    if getattr(getattr(mod, "DRAWS", None), "turn", None) is not None:     # B-TURN-4: when this head was first read
        turn_witness.note(rec, sess, delivered=True)       # the model's own read (B-DUE-3)
    turn = turn_sight(rec, _watch(mod, sess, agent_id, now), now, clock_ahead)      # a draw per turn: F1
    if turn.get("unsafe_draw"):
        return {**base, **turn}
    base = {**base, **turn}
    if mod is not None and hasattr(mod, "private"):      # the game's own reading of what only this player knows
        own_sess = {**sess, "state": {**(sess.get("state") or {}), "data": data}}
        return {**base, **mod().private(data, r_scope(sess), seat, bytes.fromhex(sig),
                                        bytes.fromhex(rec["s"]), own_sess)}
    hand, walk = BG.draw(r_scope(sess), seat, bytes.fromhex(sig), bytes.fromhex(rec["s"]))
    pool = BG._as_vec(data.get("pool") or BG.POOL)
    return {**base, "values": BG._as_dict(hand), "total": BG.TOTAL, "walk_away": walk,
            "all_goods_worth": BG.worth(hand, pool),
            "offers": BG.worth_of_offers(data.get("offers") or [], agent_id, hand),
            "reveal": "when the game ends: submit_action(session_id, 'reveal', {}) (your tools fill it in)"}


def r_scope(sess: dict[str, Any]) -> str:
    return ((((sess.get("state") or {}).get("data") or {}).get("rand") or {}).get("scope")
            or ((sess.get("config") or {}).get("rand") or {}).get("scope") or sess.get("session_id", ""))


#: This game's record, once the kept secret has been put into a reveal to send: no other act of the game follows it.
SECRET_SENT = "secret_sent"
#: The acts still sent after it: the reveal itself (a retry, a sealed bid's open) and a void.
AFTER_SECRET_ACTIONS = ("reveal", "void")


def note_secret_sent(rec: dict[str, Any] | None) -> None:
    """Record (in place) that the kept secret leaves this machine now: whatever the relay does with the reveal, every
    hidden draw of this seat can be computed by whoever read it."""
    if rec is not None:
        rec[SECRET_SENT] = True


def end_reveal_open(sess: dict[str, Any] | None, cls: Any, me: str) -> bool:
    """Whether `me` may still owe the end reveal a client sends by itself (a game whose module sets `AUTO_REVEAL`:
    Spillway v2): the table runs, is not voided, a drop was made or the play ended, and the relay shows no reveal of
    this seat. THE listing rule of the bridge's frame, its periodic pass, its look after a (re)connect and the SDK's
    listener. It only picks tables to try: whether the secret leaves is decided by the signed log and this machine's
    own clock in the reveal itself (`rand_moves.move_plan`), never by this served state."""
    if not isinstance(sess, dict) or sess.get("status") != "active":
        return False
    data = (sess.get("state") or {}).get("data") or {}
    if getattr(cls, "AUTO_OPEN", False):      # a sealed turn of Measure: every seat sealed, this one not yet open
        return bool(not data.get("voided") and data.get("phase") == "reveal" and me in (data.get("pending") or []))
    if not getattr(cls, "AUTO_REVEAL", False):
        return False
    return bool(not data.get("voided") and (data.get("ended") or data.get("moves"))
                and me not in ((data.get("rand") or {}).get("reveals") or {}))


def after_secret_problem(rec: dict[str, Any] | None, action: str) -> str:
    """Why `action` is not sent after this seat's secret left this machine, or "". A reveal ends a seat's play: a relay
    that took the secret and then serves the game as still on gets no further move from this seat (the reveal again,
    and a void, are still sent). The ONE refusal of an act made with the seat's hidden draws known."""
    if not rec or rec.get(SECRET_SENT) is not True or action in AFTER_SECRET_ACTIONS:
        return ""
    return ("not sent: this machine already sent your secret for this game (the reveal), so your hidden draws can be "
            "computed by whoever read it, and a move made now would be played with them known. The game is over for "
            "this seat: read its result with get_session. If the relay shows the game as still running, ask the "
            "relay's operator")


def whole_secret_problem(rec: dict[str, Any], served: Any) -> str:
    """Why the kept secret is not sent whole on the table the relay now serves as `served`, or "": the record names the
    game it was made for (`turn_witness.GAME`, noted by this client, never read from the relay). Served as another
    game, or a game that shows its secret a link at a time (`COMMIT_CHAIN`), nothing is sent."""
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    game = rec.get(turn_witness.GAME)
    if game is None:
        return ""
    load_bundled_modules()
    if getattr(MODULE_REGISTRY.get(str(game)), "COMMIT_CHAIN", 0):
        return "not revealed: this game never sends the secret whole (reveal_move shows one round's number at a time)"
    if game != served:
        return (f"not revealed: this machine made its secret for {game or 'another game'} and the relay now serves this "
                f"table as {served}. Your secret was not sent: ask the relay's operator")
    return ""


#: The key of a saved sealed move that names the game it was sealed for.
SEALED_FOR = "game"


def served_game_problem(rec: dict[str, Any] | None, entry: dict[str, Any] | None, served: Any) -> str:
    """Why nothing is sealed or opened on the table the relay now serves as `served`, or "". The relay's word for the
    game picks which checks run before a move leaves, so it must be the game this machine noted: beside the secret
    (`rec`, `turn_witness.GAME`) and beside the sealed move (`entry`). A secret saved with no such note fits only a
    game that draws with secrets."""
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    rec, entry = rec or {}, entry or {}
    noted = [g for g in (rec.get(turn_witness.GAME), entry.get(SEALED_FOR)) if g is not None]
    other = next((g or "another game" for g in noted if g != served), "")
    if not other and rec.get(turn_witness.GAME) is None and (rec.get("s") or rec.get(SPARE)):
        load_bundled_modules()
        if not getattr(MODULE_REGISTRY.get(str(served)), "USES_RAND", False):
            other = "a game with a secret"
    return other and (f"not sent: this machine made this table's secret or sealed move for {other}, and the relay now "
                      f"serves it as {str(served)[:64]}, so nothing was sent: ask the relay's operator")


def reveal_payload(rec: dict[str, Any] | None) -> dict[str, str] | None:
    return {"s": rec["s"], "nonce": rec["nonce"]} if rec and rec.get("s") and rec.get("nonce") else None
