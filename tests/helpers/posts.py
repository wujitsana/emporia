"""Post helpers shared across test files (moved from tests/test_posts_v2.py; bodies unchanged)."""
import secrets
import uuid
from datetime import UTC, datetime

from emporia import refs
from emporia import relay_server as rs
from emporia import relay_state, signing, wire
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as _as


def _agent(client, tag="pv"):
    a = f"{tag}_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    return a


def _stable(agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()[0]


def _root_for(reply_to):
    """What a reply to `reply_to` signs as its root: the parent's own root, or the parent."""
    if not reply_to:
        return None
    try:
        parsed = refs.parse(reply_to)
    except ValueError:
        return reply_to
    if parsed["kind"] == "post" and not parsed.get("relay"):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT root FROM posts WHERE post_id = ?", (parsed["id"],)).fetchone()
        if row and row["root"]:
            return row["root"]
    return reply_to


def _body(agent, kind="note", text="hello", tags=(), label="", topic=None, reply_to=None, quote_of=None,
          root=None):
    nonce, at = secrets.token_hex(16), datetime.now(UTC).isoformat()
    tags = [list(t) for t in tags]
    root = root or _root_for(reply_to)
    args = (_stable(agent), rs.RELAY_BASE_URL, nonce, kind, label, text, tags, topic, reply_to, quote_of, root, at)
    try:
        sig = signing.sign(agent, "post", *args)
    except signing.Refused:     # the signer's own check; the relay must refuse it too
        from emporia import identity
        sig = identity.sign(wire.signed_post_payload(*args), agent)
    return {"nonce": nonce, "kind": kind, "label": label, "text": text, "tags": tags, "topic": topic,
            "reply_to": reply_to, "quote_of": quote_of, "root": root, "at": at, "signature": sig}


def _post(client, agent, **kw):
    return client.post("/posts", json=_body(agent, **kw), headers=_as(agent))
