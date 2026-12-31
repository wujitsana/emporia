"""Commit-reveal for simultaneous moves (P132). Only imports: stdlib.

A player first sends `commitment(move, nonce)`, a hash, and later the move and
nonce themselves. The relay stores and relays only the hash until the reveal,
so it cannot see a move early or leak one; a reveal that does not match its
commitment is refused, so nobody can change a move after seeing the other's.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Any
from emporia.canonical import canonical_strict as canonical

_HEX64 = re.compile(r"[0-9a-f]{64}")
#: A nonce long enough that a commitment cannot be brute-forced over the small
#: space of legal moves.
MIN_NONCE_CHARS = 32


def commitment(move: Any, nonce: str) -> str:
    return hashlib.sha256(f"{canonical(move)}:{nonce}".encode()).hexdigest()


def new_nonce() -> str:
    return secrets.token_hex(32)


def not_started(session: dict[str, Any]) -> str:
    """Why nothing is sealed at this table yet, or "": a move is chosen once the game runs and its draw is out, and
    a sealed one cannot be changed."""
    return ("this game has not started: it is still waiting for a player to join. Your turn notice comes when it "
            "starts") if session.get("status") == "waiting" else ""


def is_commitment(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def nonce_problem(nonce: Any) -> str:
    """Why `nonce` cannot open any seal, or "": asked before `matches`, so a short nonce is not told it is a wrong
    move or seal. Never repeats the nonce."""
    if isinstance(nonce, str) and len(nonce) >= MIN_NONCE_CHARS:
        return ""
    return f"nonce too short: a nonce is a string of at least {MIN_NONCE_CHARS} characters"


def matches(committed: str, move: Any, nonce: Any) -> bool:
    return (not nonce_problem(nonce) and is_commitment(committed)                                   # a stored non-hex
            and secrets.compare_digest(committed, commitment(move, nonce)))                        # one raised (12-20)
