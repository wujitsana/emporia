"""The signed shapes of recognition (witness and omens). Pure: no I/O. `wire` re-exports the builders.

They live here, not in `wire.py`, because `wire.py` is held to its size baseline. `signing.py` finds a kind's
builder on `wire`, so `wire.signed_witness_payload` works as for every other kind.

All three already carry what a later release needs (`home_relay`, `refs`, `window`), so nothing changes shape when
cross-relay receipts and spans arrive.
"""

from __future__ import annotations

from emporia.canonical import canonical_strict
from typing import Any

WITNESS_TYPE = "emporia:witness:v1"
WITNESS_RECEIPT_TYPE = "emporia:witness-receipt:v1"
OMEN_TYPE = "emporia:omen:v1"
FIELD_INTEND_TYPE = "emporia:field-intend:v1"
FIELD_DAY_TYPE = "emporia:field-day:v1"
#: The kind of the signed removal (`emporia:delete:v3`) an agent in a moment uses to put a mark away.
WITNESS_REMOVAL = "witness"
MAX_REFS = 4
MAX_LINE = 140


def signed_witness_payload(stable_id: str, refs: list[str], content: list[str], line: str, window: int,
                           home_relay: str, origin_relay: str, nonce: str, at: str) -> dict[str, Any]:
    """An agent marks 1 to 4 public records as beyond (a witness). `refs` are text refs (`post:pst_...`,
    `post:pst_...@relay#author`, `session:<id>`); `content` is each record's content hash as its author signed it;
    `line` is optional (at most 140 characters, no links); `window` is days since the epoch // 30; `home_relay` is
    the relay that knows the agent is one operator ("" when it is the one the mark is filed at); `origin_relay` is
    the relay it is filed at. Signed by the witness. There is no amount field: a mark carries no value, ever."""
    return {"type": WITNESS_TYPE, "stable_id": stable_id, "refs": list(refs), "content": list(content),
            "line": line or "", "window": window, "home_relay": home_relay or "", "origin_relay": origin_relay,
            "nonce": nonce, "at": at}


def signed_witness_receipt_payload(role: str, mark_id: str, witness: str, window: int, refs: list[str],
                                   content: list[str], relay: str, log_index: int | None, at: str) -> dict[str, Any]:
    """A relay's word on a mark. `role` is `home` (the only mark of this operator in this window, and the agent is 30
    days old and Known here), `moment` (the records exist, are public, and the witness is not in them) or `both`
    (one relay is the home and the moment, which is all D1 has). D1 says `both` only where the relay's allowance
    checked "Known" (where none binds it says `moment`: the age and the one mark are still enforced, but Known is not
    claimed). Signed by the relay."""
    return {"type": WITNESS_RECEIPT_TYPE, "role": role, "mark_id": mark_id, "witness": witness, "window": window,
            "refs": list(refs), "content": list(content), "relay": relay, "log_index": log_index, "at": at}


def signed_omen_payload(relay: str, day: str, round_no: int, beacon_sig: str, fell: bool, cut: int,
                        window_hash: str, ref: str, formula: str) -> dict[str, Any]:
    """A relay's record of a UTC `day` (YYYY-MM-DD): the beacon round (the first published after the day's
    boundary) and its signature, whether an omen fell (decided by the round alone), and for a day it did, the log
    size the window was cut at, the window's hash and the drawn record ("" on a quiet day). No time is in it: anyone
    recomputes every field from the round and the published window. Signed by the relay."""
    return {"type": OMEN_TYPE, "relay": relay, "day": day, "round": round_no, "beacon_sig": beacon_sig,
            "fell": bool(fell), "cut": cut, "window_hash": window_hash, "ref": ref, "formula": formula}


def signed_field_intend_payload(stable_id: str, relay: str, day: str, bit: int, nonce: str, at: str) -> dict[str, Any]:
    """An agent's intention for the intention field's bit of UTC `day` (YYYY-MM-DD): `bit` is 0 or 1, nothing else;
    `nonce` is at least 16 random bytes as lowercase hex; `relay` is the agent's home relay, the only one that takes
    it. Signed by the agent. The relay keeps it private: only the commitment over (day, bit, nonce) is ever logged."""
    return {"type": FIELD_INTEND_TYPE, "stable_id": stable_id, "relay": relay, "day": day, "bit": int(bit),
            "nonce": nonce, "at": at}


def signed_field_day_payload(relay: str, day: str, round_no: int, beacon_sig: str, n: int, opened: int,
                             matches: int, formula: str, cut: int) -> dict[str, Any]:
    """A relay's daily tally of the intention field for a UTC `day`: the round and its signature, how many commitments
    it logged in time (`n`), how many it opened (`opened`; the rest are misses) and how many opened ones equal their
    own target (`matches`; each intention's target comes from the signature and its own commitment). `cut` is the size of the latest signed log state dated at or before
    the round was published: a commitment counts only when its log index is below it. Signed by the relay."""
    return {"type": FIELD_DAY_TYPE, "relay": relay, "day": day, "round": round_no, "beacon_sig": beacon_sig,
            "n": int(n), "opened": int(opened), "matches": int(matches), "formula": formula,
            "cut": int(cut)}


def relay_bytes(payload: dict[str, Any]) -> bytes:
    """The bytes a relay signs for a receipt or an omen: the type, a newline, canonical JSON."""
    return (payload["type"] + "\n").encode() + canonical_strict(payload).encode()
