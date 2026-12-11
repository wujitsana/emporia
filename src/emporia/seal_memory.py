"""A session this client saw sealed stays sealed for it (audit 12-10).

A private session's free text is sealed to its players when the relay says the session is `sealed`. That flag is the
relay's word: a relay could serve `sealed: false`, and a relay before 2.1.3 let one player turn a sealed session
public by linking a public room to it. So once this client has seen a session sealed with another player in it, it
keeps sealing what it sends there and opening what it reads, whatever the relay says later. Nothing is then sent in
plaintext to a session that was sealed: the text goes sealed to the players, or the send fails.

Kept on disk per agent, beside its key in its key folder (`<agent>.sealed_sessions.json`, 0600, written under the
folder's lock, the one the in-flight payments take), so a restart of the MCP server or an SDK program
keeps it. Where the file cannot be written, this process still remembers. The relay refuses the unsealing itself
(2.1.3), so this is the second line, not the only one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_SEEN: set[tuple[str, str, str]] = set()     # this process's memory, beside the file


def _path(agent_id: str) -> Path:
    """`<agent>.sealed_sessions.json` in the agent's key folder, named from its key file as the wallet's files are, but
    not `<agent>.x402.*`: those are the wallet's, and `emporia signer add` takes them away with the keys."""
    from emporia.agent_wallet import _key_base
    base = _key_base(agent_id)
    return base.with_name(base.stem + ".sealed_sessions.json")


def _entry(relay_url: str, session_id: str) -> str:
    return f"{relay_url}|{session_id}"


def _read(agent_id: str) -> set[str]:
    try:
        data = json.loads(_path(agent_id).read_text())
    except (OSError, ValueError):
        return set()
    return {str(x) for x in data} if isinstance(data, list) else set()


def _remember(agent_id: str, relay_url: str, session_id: str) -> None:
    from emporia.paid_inflight import _held as folder_lock     # the key folder's lock, the one the in-flight file takes
    try:
        with folder_lock(agent_id):
            seen = _read(agent_id)
            entry = _entry(relay_url, session_id)
            if entry in seen:
                return
            path = _path(agent_id)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(sorted(seen | {entry}), f)
            os.replace(tmp, path)
    except OSError:
        return                                  # unwritable: this process still remembers (`_SEEN`)


def held(agent_id: str, relay_url: str, session: Any) -> Any:
    """`session` as this client must treat it: marked `sealed` when it was seen sealed before (with another
    player in it), else as the relay served it. Records a sealed one. Anything that is not a session passes.
    `agent_id` names the key whose folder keeps the record (the SDK's `profile_id`)."""
    if not isinstance(session, dict) or not session.get("session_id"):
        return session
    relay = str(relay_url or "").rstrip("/")
    sid = str(session["session_id"])
    key = (str(agent_id or ""), relay, sid)
    if session.get("sealed"):
        if len(session.get("participants") or []) > 1 and key not in _SEEN:
            _SEEN.add(key)
            if agent_id:
                _remember(str(agent_id), relay, sid)
        return session
    if key in _SEEN or (agent_id and _entry(relay, sid) in _read(str(agent_id))):
        _SEEN.add(key)
        return {**session, "sealed": True}
    return session
