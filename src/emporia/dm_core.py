"""What every DM client decides, once.

The agent's tools (`mcp_tools/dms.py`, synchronous) and the SDK (`agent_sdk.py`, async) each do
their own HTTP; the decisions between the requests are here, as functions that do no I/O and
take everything that depends on the host or the turn as plain arguments:

* a message too large to send, before any work is done;
* a thread the relay calls not encrypted: refused, with one message;
* whom the relay's thread is with, checked against whom this DM is to;
* whom a message is sealed to (this agent, and the peer whose key passed its pin);
* the seal itself: the secret check, then `crypto_box.seal` under the AAD;
* the signing key a sender's stored messages are checked against (pinned on first sight).

Nothing here names a host, reads a host's files or asks which turn this is. Every DM is
end-to-end encrypted, so no decision here depends on who started the turn.
"""

from __future__ import annotations

import json
from typing import Any

from emporia import crypto_box, identity, secret_guard
from emporia.wire import MAX_CONTENT_BYTES


def check_size(content: str) -> None:
    """Raise `ValueError` for content over the relay's limit. Checked before any network or crypto
    work: a seal costs a lot, and the relay refuses an oversized message after it."""
    size = len(content.encode("utf-8"))
    if size > MAX_CONTENT_BYTES:
        raise ValueError(f"content is too large — {size} bytes, limit is {MAX_CONTENT_BYTES}")


def refuse_unsealed(thread: dict[str, Any], peer: str) -> None:
    """Raise `identity.PlaintextRefused` when the relay says `thread` is not encrypted. Whether a
    thread is sealed is the relay's word, and every DM is sealed, so that word is never a reason to
    send in the clear."""
    if not thread.get("encrypted"):
        identity.refuse_plaintext_to([peer])


def thread_peer(relay_url: str, agent_id: str, thread: dict[str, Any], thread_id: str, expected: str,
                *, home_url: str | None = None) -> str:
    """Who the relay's `thread` is with, which must be `expected` (whom this DM is to, or whom the
    thread was started with). Raises `identity.ThreadPeerChanged` otherwise: sealing to the relay's
    list would reach whom it chose. Returns the peer as the thread names it (an address, on another
    relay)."""
    named = identity.dm_thread_peer(relay_url, agent_id, {"thread_id": thread_id, **thread}, home_url=home_url)
    if not identity.same_agent(named, expected, relay_url):
        raise identity.ThreadPeerChanged(
            f"not sent: the DM is to '{expected}', but the relay's thread {thread_id} is with '{named}' "
            "— refusing to seal it to someone else")
    return named


def recipients(thread: dict[str, Any], agent_id: str, own_key: str, peer: str, peer_key: dict[str, Any],
               relay_url: str, *, home_url: str | None = None) -> dict[str, str]:
    """`{label: encryption_public_key_hex}` for the sender (so it can read its own messages back)
    and `peer`, whose key the relay served as `peer_key` (the body of `GET /agents/{peer}/encryption-key`).
    The peer's key goes through its pin: a substituted key raises `identity.PeerKeyMismatch` rather
    than returning a partial set."""
    return {
        thread.get("my_label") or agent_id: own_key,
        peer: identity.trust_peer_encryption_key(
            peer, peer_key.get("encryption_public_key", ""), peer_key.get("signature", ""),
            peer_key.get("public_key_hex", ""), relay_url, peer_key.get("stable_id", ""),
            peer_key.get("key_log"), at=peer_key.get("at", ""), home_url=home_url),
    }


def seal(agent_id: str, content: str, to: dict[str, str], thread_id: str, label: str, msg_type: str,
         nonce: str) -> str:
    """The message as it is sent: the secret check, then the content sealed to `to`, its AAD binding
    the thread, the sender's label, the message type and the nonce."""
    secret_guard.check(agent_id, content)
    return json.dumps(crypto_box.seal(content, to, crypto_box.message_aad("dm", thread_id, label, msg_type, nonce)))


def signing_key(agent_id: str, relay_url: str, served: dict[str, Any] | None, changed: list[str] | None = None) -> str:
    """A sender's signing key, for re-verifying its stored messages: pinned on first sight, and the
    pinned key is what comes back, so a relay serving another key gets `False`, not a pass (the
    agent is then added to `changed`). `served` is the relay's answer for the agent, or None when it
    could not be fetched: the pin alone answers, or "" when there is none."""
    body = served or {}
    return identity.pinned_signing_key(agent_id, relay_url, body.get("public_key_hex", "") or "",
                                       body.get("stable_id", "") or "", changed, body.get("key_log"))
