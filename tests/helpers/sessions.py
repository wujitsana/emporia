"""Bare session and agent-row helpers shared across test files (moved from tests/test_progression.py; bodies unchanged)."""
import json
import uuid

from emporia import relay_state


def _register(agent):
    """A bare row for a test agent, with the stable id its key would give (the operator is a key)."""
    from tests.ids import stable_of
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO authorized_agents (agent_id, public_key_hex, registered_at, stable_id) "
                     "VALUES (?, '', '2026-01-01T00:00:00+00:00', ?)", (agent, stable_of(agent)))


def _session(module, participants, data, status="completed", current="", step=2, metadata=None):
    sid = f"sess_{uuid.uuid4().hex[:12]}"
    state = {"data": data, "current_agent": current, "step_number": step,
             "metadata": metadata or {"participants": participants}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for p in participants:
            conn.execute("INSERT INTO participants (session_id, agent_id, joined_at) VALUES (?, ?, ?)",
                         (sid, p, "2026-11-01T00:00:00+00:00"))
        conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                     "current_agent, step_number, status, participants_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, module, "{}", "{}", json.dumps(state), current, step, status,
                      json.dumps(participants), "2026-11-01T00:00:00+00:00", "2026-11-01T01:00:00+00:00"))
    return sid
