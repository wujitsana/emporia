"""One home for the helpers tests use to forge a game record: edit an entry, then make the record agree with the edit
again, so only the edit is wrong. A relay that rewrote a log can do both of these, which is why the verifier must not
trust either."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from emporia import identity, wire


def rechain(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`log` with its hash chain recomputed in place (what a careful rogue relay does after editing an entry), and returned.
    A genesis entry is skipped and starts the chain again; an entry without a `parent_block_hash` is not given one."""
    prev = "GENESIS"
    for e in log:
        if e.get("genesis"):
            prev = "GENESIS"
            continue
        frame = (f"{prev}:{e.get('sender', '')}:{e.get('action', '')}:"
                 f"{json.dumps(e.get('payload', {}), sort_keys=True)}:{e.get('signature', '')}")
        if "parent_block_hash" in e:
            e["parent_block_hash"] = prev
        e["block_hash"] = prev = hashlib.sha256(frame.encode("utf-8")).hexdigest()
    return log


def resign_move(e: dict[str, Any], sid: str) -> None:
    """The signature of the entry's own sender over its move as it now reads (the one place a move is signed again; what a
    relay with one player's key can have made)."""
    body = wire.signed_action_payload(e.get("stable_id", ""), e["action"], e["payload"], e.get("rationale", ""), sid,
                                      e["step_number"], say=e.get("say", ""), model_commit=e.get("model_commit", ""),
                                      say_tags=e.get("say_tags"))
    e["signature"] = identity.sign(body, e["sender"])
