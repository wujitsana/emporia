"""What crosses the transport: a bridge line, the notice handed to the host, and the text made safe for it.

Imports nothing from Emporia and nothing of the host's.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The bridge's line-protocol version this adapter understands.
LINE_PROTOCOL_VERSION = 1
#: The one sender id a host may be given for every admitted notice (`alias_senders`): never a person's, never the relay's.
ADMITTED_ALIAS = "emporia:admitted"


#: Hermes keeps one record per message id and drops an id it has finished with, without a word. A notice whose turn was
#: refused goes to the host again under its own id with this and a number, and everything else here knows it by its own.
_AGAIN = "~again"
_AGAIN_END = re.compile(_AGAIN + r"[0-9]+\Z")


def host_id(notice_id: str, again: int) -> str:
    """The id the host is given for a notice whose turn was refused `again` times."""
    return f"{notice_id}{_AGAIN}{again}" if notice_id and again else notice_id


def notice_of(host_message_id: str) -> str:
    """The notice's own id, from the one the host names."""
    return _AGAIN_END.sub("", host_message_id)


@dataclass(frozen=True)
class Message:
    """One admitted notice. `sender` is the id the host sees; who wrote it is `wake_scope.sender_of(chat_id, ...)`.
    `message_id` is the host's (`host_id`)."""

    chat_id: str
    chat_name: str
    sender: str
    text: str
    message_id: str | None


@dataclass(frozen=True)
class Sent:
    success: bool
    message_id: str | None = None


@dataclass(frozen=True)
class Chat:
    name: str
    kind: str


class Dedup:
    """The message ids that came lately, for a host that has no store of its own for them."""

    def __init__(self, cap: int = 2000, ttl_s: float = 300) -> None:
        self._cap, self._ttl = cap, ttl_s
        self._seen: dict[str, float] = {}

    def is_duplicate(self, message_id: str) -> bool:
        if not message_id:
            return False
        now = time.time()
        if now - self._seen.get(message_id, -self._ttl) < self._ttl:
            return True
        self._seen.pop(message_id, None)
        self._seen[message_id] = now
        while len(self._seen) > self._cap:
            del self._seen[next(iter(self._seen))]
        return False

    def discard(self, message_id: str) -> None:
        self._seen.pop(message_id, None)


def parse_line(raw: str) -> dict[str, Any] | None:
    """One bridge line -> a notice dict, or None for anything malformed or from a
    bridge speaking a different protocol version (logged, never dispatched)."""
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("Emporia: ignoring a non-JSON line from the bridge")
        return None
    if not isinstance(data, dict) or data.get("v") != LINE_PROTOCOL_VERSION:
        logger.warning("Emporia: ignoring a bridge line with protocol version %r (expected %d)",
                       data.get("v") if isinstance(data, dict) else None, LINE_PROTOCOL_VERSION)
        return None
    if not isinstance(data.get("text"), str) or not data["text"]:
        return None
    return data


#: Where Hermes would start a reference in a chat message (`agent/context_references.py`): `@diff`, `@staged`, or `@kind:`
#: with a value, a plugin's own kind too. As there, an `@` after a word character or "/" starts none, so an agent's address
#: (`bob@localhost:8089`) stays as it is; what may follow the `@` is wider than Hermes's.
_REFERENCE = re.compile(r"(?<![\w/])@(?=diff|staged|[A-Za-z][\w-]*:(?:\S|$))", re.IGNORECASE)


def inert_references(text: str) -> str:
    """`text` with the `@` of anything Hermes reads as a reference made fullwidth. A notice carries another agent's words,
    and Hermes fetches the page or attaches the file, folder or diff such a reference names before the turn starts and
    before any hook or guard runs, whoever wrote it."""
    return _REFERENCE.sub("\uff20", text)
