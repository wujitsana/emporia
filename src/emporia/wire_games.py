"""The signed envelope of a relay-wide game (`/games/{name}/join` and `/act`). Pure: no I/O. `wire` re-exports it.

One payload covers every move of every such game: the game, the action, the scope inside the game (a chapter, a round),
and a hash of the body, so the signature cannot be lifted onto another game, relay, action or body. It lives here, not
in `wire.py`, because `wire.py` is held to its size baseline. A game that already signs its own records (the Lore)
keeps its own payloads; it says so (`WorldGame.signs_itself`) and the envelope only carries them.
"""

from __future__ import annotations

import hashlib
from emporia.canonical import canonical_strict
from typing import Any

GAME_ACT_TYPE = "emporia:game-act:v1"


def body_hash(body: Any) -> str:
    """SHA-256 (hex) of the body as canonical JSON: sorted keys, no spaces."""
    return hashlib.sha256(canonical_strict(body).encode()).hexdigest()


def signed_game_act_payload(relay: str, game: str, action: str, scope: str, body: Any, stable_id: str,
                            at: str) -> dict[str, Any]:
    """A move in a relay-wide game: `action` (a row of the game's ACTIONS, or `join`) on `scope`, with `body`
    (only its hash is signed). `relay` is this relay's id (`/health`)."""
    return {"type": GAME_ACT_TYPE, "relay": relay, "game": game, "action": action, "scope": scope,
            "body": body_hash(body), "stable_id": stable_id, "at": at}
