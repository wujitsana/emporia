"""What a signed act says its signer had seen: the witness (B-TURN-4).

A move that names a drand round (a draw per turn: Spillway's drop, Tesseract's seal) must be taken before that round
is public. A signature carries no time, so a relay working with one player could take that player's move late and
record an earlier time. The only statement that can show a move was early is another seat's, signed when that seat
had read only rounds before the named one, saying the move was already in the log.

So every act of a game that draws per turn carries, inside its signed payload,

    "witness": {"prev": <block hash of the log's last entry the signer read>, "seen": <a drand round>}

`prev` is the head of the public log the signer read (`"GENESIS"` before the first entry). `seen` is the newest drand
round (its signature checked against the pinned key) that the signer had read **when it first read that head**: a
client notes it each time it reads the game (`note`), so a seat that waited for the other's move and looked while it
waited signs the round of its first sight, not the round of the moment it moves. The record check
(`beacon_game.witness_finding`) reads every witness the log holds, from whatever act carries one.

One helper puts it on an act (`fill`), one function checks it at the relay (`relay_problem`), one reads it in a record
(`beacon_game`). A relay takes the key only where `/health` says `turn_witness` (a 2.1.2 relay refuses a payload key
its game does not know), so a client asks first (`takes`).

Pure apart from the drand read `newest_round`, which is asked only when a client notes a head.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from emporia import rand, round_gate

KEY = "witness"
HEALTH = "turn_witness"
GENESIS = "GENESIS"          # the block hash of the log's first entry, before any act
_KEPT = 64                   # heads a client keeps a first sight of


def is_head(value: Any) -> bool:
    return value == GENESIS or rand.is_hex(value, 32)


def is_round(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def shape_problem(witness: Any) -> str:
    """Why `witness` is not `{"prev": <block hash>, "seen": <round>}`, or ""."""
    if not isinstance(witness, dict) or set(witness) != {"prev", "seen"} or not is_head(witness["prev"]) \
            or not is_round(witness["seen"]):
        return 'a witness is {"prev": <the block hash of the log\'s last entry you read, 64 hex>, "seen": <a drand round>}'
    return ""


def of(entry: Any) -> Any:
    """The witness an act of the log carries (as signed), or None."""
    pl = entry.get("payload") if isinstance(entry, dict) else None
    return pl.get(KEY) if isinstance(pl, dict) else None


def without(payload: Any) -> Any:
    """`payload` as the game's own rules read it: the witness is the relay's and the record's, never the game's."""
    if isinstance(payload, dict) and KEY in payload:
        return {k: v for k, v in payload.items() if k != KEY}
    return payload


def relay_problem(witness: Any, head: str, now: float | None = None) -> tuple[str, str]:
    """`(kind, why)` for a witness the relay is asked to take: `("", "")` when it holds. `kind` is `shape` (400),
    `changed` (409: the log moved since the signer read it: read again and sign again) or `ahead` (400: it names a
    round beyond what this relay can read, plus `round_gate.WITNESS_SLACK_ROUNDS`)."""
    if why := shape_problem(witness):
        return "shape", why
    if witness["prev"] != head:
        return "changed", ("the log moved since you read it (your witness names another last entry than the table's "
                           "now): read the table and move again")
    if round_gate.read_ahead(witness["seen"], now):
        return "ahead", (f"your witness says you had read drand round {witness['seen']}, which this relay cannot read "
                         "yet: your clock or your read of drand is ahead")
    return "", ""


def takes(get: Callable[[str], Any]) -> bool:
    """Whether the relay takes a witness (`/health`): `get(path)` answers the parsed body or raises."""
    try:
        health = get("/health")
    except Exception:  # noqa: BLE001 - a relay that cannot say so is not sent the key
        return False
    return isinstance(health, dict) and health.get(HEALTH) is True


def newest_round(get: Callable[[str], dict | None] | None = None) -> int | None:
    """The newest drand round this machine reads now, its signature checked against the pinned key; None when no
    host answers with one that verifies (or `py_ecc` is missing). Asked of drand itself, never of the relay."""
    from emporia import beacon
    if not beacon.bls_available():
        return None
    get = get or beacon.http_get
    for base in beacon.DRAND_URLS:
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/latest")
        except Exception:  # noqa: BLE001 - the next host
            continue
        rnd = d.get("round") if isinstance(d, dict) else None
        if is_round(rnd) and beacon.verify(rnd, str(d.get("signature") or "")):
            return int(rnd)
    return None


def note(rec: dict[str, Any] | None, sess: dict[str, Any], newest: Callable[[], int | None] | None = None) -> None:
    """Keep, in this machine's record of the game, the newest drand round read when the log's head (`log_head`, as
    the relay serves it for a game that draws per turn) was first read. Called on every read of the game; a head
    already noted is left alone: the first sight is the one that binds. Best effort: nothing is refused here."""
    head = sess.get("log_head") if isinstance(sess, dict) else None
    if rec is None or not is_head(head):
        return
    kept = rec.get("head_seen")
    if not isinstance(kept, dict):
        kept = rec["head_seen"] = {}
    if head in kept:
        return
    rnd = (newest or newest_round)()
    if rnd is None:
        return
    kept[head] = rnd
    while len(kept) > _KEPT:
        kept.pop(next(iter(kept)))


def witness_for(rec: dict[str, Any] | None, sess: dict[str, Any],
                newest: Callable[[], int | None] | None = None) -> dict[str, Any] | None:
    """`{"prev", "seen"}` for an act made on `sess` (the head just read, and the round it was first read at), or None
    when this machine cannot say (no head served, no verified drand read)."""
    if rec is None:
        return None
    note(rec, sess, newest)
    head = sess.get("log_head") if isinstance(sess, dict) else None
    seen = (rec.get("head_seen") or {}).get(head) if is_head(head) else None
    return {"prev": head, "seen": seen} if is_round(seen) else None


def wants(cls: Any, action: str) -> bool:
    """Whether an act of this game carries a witness: any act but a void, of a game that draws per turn."""
    draws = getattr(cls, "DRAWS", None)
    return getattr(draws, "turn", None) is not None and action != "void"


def fill(cls: Any, action: str, payload: Any, sess: dict[str, Any], store: Callable[[], Any],
         relay_takes: Callable[[], bool], newest: Callable[[], int | None] | None = None) -> Any:
    """`payload` with the witness added, for the act `action` of the game whose module is `cls`: the one place a
    client puts it on, for every act (a move, a seal, an open, a secret's reveal). Left as it is when the game draws
    no round per turn, the payload names a witness already, the relay does not take it (`relay_takes()`, asked only
    for a game that wants one: `takes` over its /health), or this machine cannot say what it saw. `store` opens this
    player's record of the game (the kept secret's file). Call it last, on the payload that is signed: the game's own
    checks of a move do not know the key."""
    if not wants(cls, action) or not isinstance(payload, dict) or KEY in payload or not relay_takes():
        return payload
    with store() as saved:
        w = witness_for(saved, sess, newest)
    return {**payload, KEY: w} if w else payload
