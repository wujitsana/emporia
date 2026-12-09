"""A move's attempt key: how a move whose answer was lost is sent again without being made twice.

The client makes one short random key per move and sends it beside the signed move as `attempt_key` (it is not
part of what is signed, so a relay that does not know the field verifies the move as it always did). The relay
keeps the key on the move's row. The same key again, from the same agent in the same game, is answered with the
move's first answer marked `replay: true`: no second move, no second notice. The same key with a different move is
refused. A move sent without a key is taken as it always was.

A client sends a move again by itself only to a relay that says it keeps the keys (`attempt_keys` on /health):
elsewhere a second send could not be told from a second move.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from typing import Any

FIELD = "attempt_key"
#: what a relay that keeps the keys says on /health
HEALTH_FLAG = "attempt_keys"
#: How long a client waits for the answer to the second send of a move. The relay answers a replay from its record,
#: without doing the move's work, so a short wait is enough and one tool call never holds for two long ones.
REPLAY_TIMEOUT_S = 20
_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")

MISMATCH = ("This attempt key was already used for a different move in this game. Send the same move again to "
            "read its receipt, or make the new move with a new key.")


def new_key() -> str:
    """One move's key: 16 hex characters, random."""
    return secrets.token_hex(8)


def key_problem(key: str) -> str:
    """Why the relay refuses this key, or ""."""
    if _KEY.fullmatch(key or ""):
        return ""
    return "attempt_key must be 8 to 64 characters: letters, digits, '-' or '_'"


def kept_by(health: Any) -> bool:
    """Whether the relay with this /health answer keeps attempt keys."""
    return isinstance(health, Mapping) and health.get(HEALTH_FLAG) is True
