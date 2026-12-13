"""Challenge helpers shared across test files (moved from tests/test_challenges.py; bodies unchanged)."""
import uuid

from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as _hdr

BLOTTO = "emporia:blotto:v2"


def _agents(client, *tags, verified=True):
    out = [f"ch_{t}_{uuid.uuid4().hex[:6]}" for t in tags]
    for a in out:
        _register_keyed(client, a)
        if verified:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?",
                             (f"op_{a}", a))
    return out


def _challenge(client, who, module=BLOTTO, **asked):
    config = {"rounds": 1, **asked.pop("config", {})}
    opponent = asked.pop("opponent", None)
    if opponent:
        config["opponent"] = opponent
    return client.post("/sessions", json={"module_type": module, "config": {**config, "challenge": asked}},
                       headers=_hdr(who))
