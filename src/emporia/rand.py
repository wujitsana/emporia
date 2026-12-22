"""The randomness service `emporia:rand:v1` (architecture-v2 section 5.1). Stdlib only.

The relay never generates randomness a party could gain from. Draws come from a public beacon
(drand's `quicknet` chain, see `emporia.beacon`) named by each player's commitment *before* the
round exists, mixed with the player's own secret for private draws:

    rand    = sha256(F("emporia:rand:v1", scope, purpose, beacon_sig [, sorted reveals]))
    priv_i  = sha256(F("emporia:rand-private:v1", scope, seat, purpose, beacon_sig, s_i))

`F` joins its parts with a 4-byte big-endian length before each, so no two part lists give the
same bytes. `beacon_sig` is the raw 48-byte signature of the round. `s_i` is a 32-byte secret the
player committed to as sha256(s_i || nonce_i) before the round. Only player i can compute
`priv_i`; everyone can check it once `s_i` is revealed.

There is no other source of randomness: with the round out of reach a game waits for it, and ends
as a void with no loser if it stays out of reach for good (`rand_game.beacon_lost`). A draw is never
made from the players' revealed secrets alone: the last to reveal would choose it. A *private* draw
needs the beacon as well, for the same reason.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

LABEL_PUBLIC = "emporia:rand:v1"
LABEL_PRIVATE = "emporia:rand-private:v1"
LABEL_SEEN = "emporia:rand-seen:v1"

#: Pinned from the live chain (api.drand.sh/<hash>/info, read 2026-11-06). Verified in
#: `emporia.beacon` against `PUBLIC_KEY`; the genesis and period are what `round_time` uses.
CHAIN_HASH = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
SCHEME = "bls-unchained-g1-rfc9380"
PERIOD_S = 3
GENESIS = 1692803367
PUBLIC_KEY = ("83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c8c4b450b6a0a6c3ac6a577"
              "6a2d1064510d1fec758c921cc22b0e17e63aaf4bcb5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09"
              "e76eae8991ef5ece45a")

#: A commitment names a round at least this many rounds (30 s) after its own signing time.
MIN_LEAD_ROUNDS = 10
#: What the agent clients choose: a margin for the other side's client to see the commitment.
CLIENT_LEAD_ROUNDS = 30
#: The furthest ahead a commitment may name a round: 1200 rounds (one hour), forty times what clients name. Without
#: a cap a joiner could name round 10**18: the seat was taken, then the game could not compute its start time (a 500)
#: and sat full and waiting. A round this far out is refused with a 400 before any seat is taken.
MAX_LEAD_ROUNDS = 1200
#: The most a client adds to the round it names because a relay's clock read ahead of its own (`round_gate.relay_ahead`):
#: 40 rounds, the two minutes a relay tolerates in a signed time. A relay can only push a round later this way.
MAX_RELAY_AHEAD_ROUNDS = 40
#: The furthest ahead a table's round may be when the table FILLS: 200 rounds (ten minutes). A commitment may name a
#: round up to an hour out (`MAX_LEAD_ROUNDS`), and a full table is a running game in which nothing is dealt before
#: its round and leaving counts as a walk-away, so one far round made every seat wait up to an hour. The join that
#: would fill such a table is refused before any seat is taken (`round_gate.far`), and a client does not sit down at
#: one. Well above what a client names (30 rounds, at most 70 with `MAX_RELAY_AHEAD_ROUNDS`, plus two minutes of clocks
#: apart), so a table of honest commitments is never refused.
MAX_FILL_LEAD_ROUNDS = 200
#: Whether the relay's own clock also gates commitments (always, outside tests; see `relay_clock_problem`).
RELAY_CLOCK_CHECK = True

#: A move that names the round its *next* draw comes from (a draw per turn): the relay takes it only when
#: the round is at least MIN rounds (9 s) and at most MAX rounds (2 min) after its own clock. The client
#: names `CLIENT_TURN_LEAD_ROUNDS` ahead: 20 rounds (60 s), half the limit's floor (`MAX_TURN_LEAD_ROUNDS`, below). The
#: round must stay in the future long enough for another seat to be told of the move (`move_landed`), read the game
#: and sign that it did before the round is public (`turn_witness`); the other side needs about that long to think
#: anyway.
MIN_TURN_LEAD_ROUNDS = 3
CLIENT_TURN_LEAD_ROUNDS = 20

MAX_TURN_LEAD_ROUNDS = 40


def client_lapse_wait(k: int) -> int:
    """The rounds a seat's model must have held its turn (counted from the hand-over) before a client signs a lapse for the end
    on the clock, `k` the rounds of the move limit (`clock_rounds.k_rounds`): the limit's `k`, less the lead
    (`CLIENT_TURN_LEAD_ROUNDS`, 20 rounds) that covers a late frame, never more than a third of `k`. So the wait is always at
    least two thirds of the limit and 1 or more: at a limit of 60 s or less a lead of 20 rounds used to make it 0 or less,
    and a relay that handed the turn and ended the game on its clock at once got the seat to sign (B-DUE-4). At the default
    600 s limit (k = 200) it is 180 rounds, as before. One reading for the two-seat and the three-seat guards."""
    return max(1, k - min(CLIENT_TURN_LEAD_ROUNDS, k // 3))


def _f(*parts: bytes | str | int) -> bytes:
    out = b""
    for p in parts:
        b = p if isinstance(p, bytes) else str(p).encode()
        out += len(b).to_bytes(4, "big") + b
    return out


def uint(digest: bytes) -> int:
    return int.from_bytes(digest, "big")


def rand(scope: str, purpose: str, beacon_sig: bytes = b"", reveals: list[str] | tuple[str, ...] = ()) -> bytes:
    """A public draw from the round's beacon signature. `reveals` is a hashed-in extra that no game passes: a draw is
    never made from the players' secrets alone (`beacon_sig` empty)."""
    return hashlib.sha256(_f(LABEL_PUBLIC, scope, purpose, beacon_sig, *sorted(reveals))).digest()


def priv(scope: str, seat: int, purpose: str, beacon_sig: bytes, s: bytes) -> bytes:
    """Player `seat`'s private draw. `beacon_sig` is required: see the module doc."""
    if not beacon_sig:
        raise ValueError("a private draw needs the beacon")
    return hashlib.sha256(_f(LABEL_PRIVATE, scope, seat, purpose, beacon_sig, s)).digest()


def commit_hash(s: bytes, nonce: bytes) -> str:
    """sha256(s || nonce), hex: what a player signs before the round."""
    return hashlib.sha256(s + nonce).hexdigest()


def seen_hash(commits: Iterable[dict[str, Any]], seat: int) -> str:
    """What the player taking `seat` signs with its commitment (`wire.signed_rand_seen_payload`): the
    commitments of the seats before its own, each as "seat:hash:beacon_round", in seat order. With it the
    set is closed behind every join: nobody can be put in, or changed, ahead of a player who signed."""
    rows = sorted((c["seat"], c["hash"], c["beacon_round"]) for c in commits if c["seat"] < seat)
    return hashlib.sha256(_f(LABEL_SEEN, *(f"{s}:{h}:{r}" for s, h, r in rows))).hexdigest()


def closed_hash(commits: Iterable[dict[str, Any]]) -> str:
    """What a seat signs in its confirmation of the closed table (`wire.signed_rand_confirm_payload`): `seen_hash` over
    every commitment, as the set every seat is scored on. Two seats shown different last commitments sign different
    hashes, and the record holds only one."""
    rows = list(commits)
    return seen_hash(rows, len(rows))


def new_secret() -> tuple[str, str]:
    """(s, nonce) as hex, 32 random bytes each."""
    return secrets.token_hex(32), secrets.token_hex(32)


#: A void is refused from this long before the round is published: the relay's clock may run a little slow, and a
#: player who read the round at drand must not still be able to void its deal. Clients void at least 10 s before, which
#: leaves an honest player time to see, decide and deliver.
VOID_CUTOFF_S = PERIOD_S


def void_closed(round_no: int, now_ts: float) -> bool:
    """True when a `void` naming `round_no` is too late at `now_ts` (one period before the round is published)."""
    from emporia import round_gate
    return round_gate.void_closed(round_no, now_ts)


def round_time(round_no: int) -> float:
    """Unix time at which `round_no` is published."""
    return GENESIS + (round_no - 1) * PERIOD_S


def round_at(ts: float) -> int:
    """The round current at unix time `ts` (the last one published)."""
    return int((ts - GENESIS) // PERIOD_S) + 1


def to_ts(when: str | datetime) -> float:
    if isinstance(when, str):
        when = datetime.fromisoformat(when.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.timestamp()


# The checks below are asked here and answered in `emporia.round_gate`, the one place a round is compared with a
# clock (imported when a check runs: it reads the limits above).

def commit_round_problem(signed_at: str, beacon_round: object) -> str:
    """Why a commitment signed at `signed_at` may not name `beacon_round`, or ""."""
    from emporia import round_gate
    return round_gate.check("commit", beacon_round, signed_at, by="signer").words


def relay_clock_problem(beacon_round: int, now_ts: float) -> str:
    """Why the relay, by its own clock at `now_ts`, refuses a commitment naming `beacon_round`, or "". The
    signed `at` is the signer's word (it may be minutes old), so the round must also still be MIN_LEAD_ROUNDS
    ahead of the relay's now. A late joiner of a waiting game is fine: the game's round is the latest any
    commitment names, its own included, so it is still in the future and nobody can see the deal; a table's
    round exists only once every seat is in, and a full table takes no joins."""
    from emporia import round_gate
    return round_gate.check("commit", beacon_round, now_ts, by="relay").words


def client_turn_round(now_ts: float) -> int:
    """The round a client names in its move at unix time `now_ts`."""
    return round_at(now_ts) + CLIENT_TURN_LEAD_ROUNDS


def turn_round_problem(now_ts: float, round_no: object, local_ts: float | None = None) -> str:
    """Why a move taken at unix time `now_ts` may not name `round_no` for its next draw, or "". `local_ts`: the
    uncorrected clock of a relay whose `now_ts` is the beacon-corrected one (`round_gate.check`)."""
    from emporia import round_gate
    return round_gate.check("turn", round_no, now_ts, local=local_ts).words


def is_hex(value: object, nbytes: int) -> bool:
    if not isinstance(value, str) or len(value) != 2 * nbytes:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return value == value.lower()
