"""Dual-track hash-chained session audit log for Emporia.

Two tracks per session:
  private/  — full event log, not shared; never leaves this node
  public/   — SHA-256 hash-chained receipt log for dispute resolution

Public log chain: each entry hashes (prev_hash + sender + action + payload + signature)
so tampering with any entry invalidates all subsequent hashes.

Replaces the PTGS triple-write pattern (two DBs + daily JSONL) with a clean two-track
pattern. Use for per-session auditability, not as the primary message store.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

def _default_base() -> Path:
    """EMPORIA_AUDIT_DIR, else the active agent profile's data folder, else a `.local` folder beside the process (like the
    log folder). Never `~/.hermes/emporia_audit` (R10): that was a guess at whose profile it was."""
    given = os.getenv("EMPORIA_AUDIT_DIR", "").strip()
    if given:
        return Path(given).expanduser()
    from emporia import profile_paths
    home = profile_paths.active_path()
    if home is not None and profile_paths.writable_root_ok(home):
        return profile_paths.of(home).file("audit")
    return Path(".local") / "emporia_audit"


_AUDIT_BASE = _default_base()
_PRIVATE_DIR = _AUDIT_BASE / "private"
_PUBLIC_DIR = _AUDIT_BASE / "public"


def _ensure_dirs() -> None:
    _PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    _PUBLIC_DIR.mkdir(parents=True, exist_ok=True)


def open_dual_session(session_id: str, peer_agent_id: str, topic: str) -> None:
    """Initialize both audit log files for a new session."""
    _ensure_dirs()
    private_path = _PRIVATE_DIR / f"{session_id}.jsonl"
    if not private_path.exists():
        private_path.write_text("")

    public_path = _PUBLIC_DIR / f"{session_id}.jsonl"
    if not public_path.exists():
        genesis = {
            "session_id": session_id,
            "peer": peer_agent_id,
            "topic": topic,
            "genesis": True,
            "block_hash": "GENESIS",
            "timestamp": int(time.time()),
        }
        public_path.write_text(json.dumps(genesis) + "\n")


def log_private_event(session_id: str, sender: str, event_type: str, content: Any) -> None:
    """Append a private event line (not shared)."""
    _ensure_dirs()
    path = _PRIVATE_DIR / f"{session_id}.jsonl"
    entry = {
        "timestamp": int(time.time()),
        "sender": sender,
        "event_type": event_type,
        "content": content,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def log_public_receipt(
    session_id: str,
    sender: str,
    action: str,
    payload: dict[str, Any],
    signature: str,
    step_number: int | None = None,
    rationale: str | None = None,
    say: str | None = None,
    stable_id: str = "",
    model_commit: str = "",
    say_tags: Any = None,
) -> str:
    """Append a hash-chained public receipt. Returns the new block_hash.

    P144: `step_number` and `rationale` are recorded too — the player's
    signature covers them (wire.signed_action_payload), so without them nobody
    outside the relay could re-check a signature, only the relay's word."""
    _ensure_dirs()
    path = _PUBLIC_DIR / f"{session_id}.jsonl"

    # Read last block hash
    prev_hash = "GENESIS"
    if path.exists():
        lines = path.read_text().strip().split("\n")
        for line in reversed(lines):
            if line.strip():
                try:
                    last = json.loads(line)
                    prev_hash = last.get("block_hash", "GENESIS")
                    break
                except json.JSONDecodeError:
                    pass

    serialized_frame = f"{prev_hash}:{sender}:{action}:{json.dumps(payload, sort_keys=True)}:{signature}"
    block_hash = hashlib.sha256(serialized_frame.encode("utf-8")).hexdigest()

    entry = {
        "timestamp": int(time.time()),
        "sender": sender,
        "action": action,
        "payload": payload,
        "signature": signature,
        "parent_block_hash": prev_hash,
        "block_hash": block_hash,
        **({"step_number": step_number} if step_number is not None else {}),
        **({"rationale": rationale} if rationale is not None else {}),
        **({"say": say} if say else {}),  # P148: signed with the move
        # the mover's stable id (what its signature names it by) and the model it committed to, if declared
        **({"stable_id": stable_id} if stable_id else {}),
        **({"model_commit": model_commit} if model_commit else {}),
        **({"say_tags": say_tags} if say and say_tags else {}),
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
    return block_hash


def head_of(session_id: str) -> str:
    """The block hash of the public log's last entry ("GENESIS" for a log with none, "" when it cannot be read): the
    head a signed act's witness names (`emporia.turn_witness`). Reads the file's end, not the whole log."""
    _ensure_dirs()
    path = _PUBLIC_DIR / f"{session_id}.jsonl"
    if not path.exists():
        return ""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            span = 1 << 16
            while True:
                f.seek(max(0, size - span))
                lines = [x for x in f.read().split(b"\n") if x.strip()]
                if len(lines) > 1 or size <= span:        # a whole last line is held once there is one before it
                    break
                span *= 4
        last = json.loads(lines[-1]) if lines else None
    except (OSError, ValueError, AttributeError):
        return ""
    from emporia import turn_witness
    return turn_witness.head_of_chain([last] if isinstance(last, dict) else [])


def get_public_log(session_id: str) -> list[dict[str, Any]]:
    """Return all public receipt entries for a session."""
    path = _PUBLIC_DIR / f"{session_id}.jsonl"
    if not path.exists():
        return []
    entries = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return entries


def verify_chain(session_id: str) -> tuple[bool, str]:
    """Verify the hash chain integrity of a session's public receipt log.

    Returns (ok, message). Reads the log; a caller that already holds the
    entries should call `verify_chain_entries()` instead — P44 found the relay's
    own audit route doing both, which read and JSON-parsed the whole file twice
    per request.
    """
    return verify_chain_entries(get_public_log(session_id))


def verify_chain_entries(entries: list[dict[str, Any]]) -> tuple[bool, str]:
    """The verification itself, over entries the caller already has.

    Split out at P44 so `GET /sessions/{id}/audit` — which returns the entries
    in its own response body — can read the log once and verify what it is about
    to serve, rather than verifying one read and serving a second.
    """
    if not entries:
        return True, "empty log"

    prev_hash = "GENESIS"
    for i, entry in enumerate(entries):
        if entry.get("genesis"):
            prev_hash = "GENESIS"
            continue
        sender = entry.get("sender", "")
        action = entry.get("action", "")
        payload = entry.get("payload", {})
        signature = entry.get("signature", "")
        expected_frame = f"{prev_hash}:{sender}:{action}:{json.dumps(payload, sort_keys=True)}:{signature}"
        expected_hash = hashlib.sha256(expected_frame.encode("utf-8")).hexdigest()
        if entry.get("block_hash") != expected_hash:
            return False, f"hash mismatch at entry {i}: expected {expected_hash}, got {entry.get('block_hash')}"
        prev_hash = entry["block_hash"]

    return True, f"chain valid ({len(entries)} entries)"
