"""P256: the transparency log, read only and public (translog.py).

Anyone may check a relay's log, so nothing here needs a credential: the leaves
are hashes and commitments, never content.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from emporia import relay_server as rs
from emporia import translog
from emporia import relay_state

router = APIRouter()


def _on() -> None:
    if not translog.enabled():
        raise HTTPException(404, "this relay keeps no transparency log (EMPORIA_TRANSPARENCY_LOG is off)")


@router.get("/log/state")
async def log_state(size: int | None = None):
    """The latest signed log state, or the one signed at `size`."""
    _on()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        state = translog.state_at(conn, size) if size is not None else translog.latest_state(conn)
    if state is None:
        raise HTTPException(404, "no log state signed at that size" if size is not None else "no log state signed yet")
    return state


@router.get("/log/entries")
async def log_entries(start: int = 0, end: int | None = None, ref: str = "", limit: int = 100):
    """Leaves from `start` (to `end`), oldest first, at most `limit` (1000). With
    `ref`, only the leaves filed under it — an agent's key step, or a commitment
    recomputed from a record its holder has."""
    _on()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return {"entries": translog.entries(conn, max(0, start), end, ref, limit)}


def _sized(conn, size: int | None) -> int:
    _on()
    held = translog.latest_state(conn)
    n = size if size is not None else (held["size"] if held else 0)
    if not n or translog.state_at(conn, n) is None:
        raise HTTPException(404, "proofs are given against a signed log state: no state at that size")
    return n


@router.get("/log/proof/inclusion")
async def log_inclusion_proof(index: int, size: int | None = None):
    """Proof that leaf `index` is in the log of `size` (default: the latest signed state)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        n = _sized(conn, size)
        if not 0 <= index < n:
            raise HTTPException(400, f"index must be between 0 and {n - 1}")
        return {"index": index, "size": n, "leaf_hash": translog.leaf_at(conn, index).hex(),
                "proof": [h.hex() for h in translog.stored_inclusion_proof(conn, index, n)]}


@router.get("/log/proof/consistency")
async def log_consistency_proof(first: int, second: int | None = None):
    """Proof that the log of size `second` (default: latest) only added to the log of size `first`."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        n = _sized(conn, second)
        if translog.state_at(conn, first) is None:
            raise HTTPException(404, "no log state signed at the first size")
        if not 0 < first <= n:
            raise HTTPException(400, "first must be between 1 and second")
        return {"first": first, "second": n,
                "proof": [h.hex() for h in translog.stored_consistency_proof(conn, first, n)]}


@router.get("/log/epochs")
async def log_epochs():
    """P269: every log this relay has kept. A rebuild starts a new one; its entry
    carries the old log's last signed state and the relay's signed hand-over, so a
    client that kept an old state sees a new log, named and signed, not a rewrite."""
    _on()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return {"epoch": translog.epoch(conn), "epochs": translog.epochs(conn)}


@router.get("/log/seen")
async def log_seen():
    """P281 (step 3): the log states this relay was given by the relays it links
    to, as each one signed it, with what checking them found. Served whether or
    not this relay keeps a log of its own. A client compares the state it kept
    of a relay with the one that relay gave here: two states signed by one relay
    that do not fit together prove it showed two histories."""
    from emporia import logcheck
    data = logcheck.load(logcheck.PEER_FILE)
    # `shown`: what each linked relay holds of this relay's own log, checked against it (2.1; additive)
    return {"relay": rs.RELAY_BASE_URL, "relays": data.get("relays") or {}, "shown": logcheck.shown_summary(data)}
