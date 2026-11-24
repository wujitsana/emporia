"""Who is one operator, as this relay groups its agents: the opaque unit tokens and the labels an agent has held.

Neutral ground for the rules that must read the same wherever they apply: the x factor's "never self, nor an agent of
your operator" (`recognition_db`) and the blessing's (`routes/blessing`). One reading of "same operator", over every
label either agent has held (`operator_log`), so a new label frees nobody. The tokens are this relay's own grouping and
never leave it: a route never says which agents are one operator.

Not pure: it uses the relay's database (`emporia.relay_server` is reached at call time, so this module imports
before it or after it alike).
"""

from __future__ import annotations

from emporia import lore_ledger as L
from emporia import operators


class Refused(Exception):
    """A refusal a route answers with: `status` and a sentence for the agent."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status, self.why = status, why


def _who():
    from emporia.routes.standing import _who as who
    return who()


def unit_of(who, agent: str) -> str:
    """The opaque operator unit token of `agent`: this relay's own grouping, never published."""
    from emporia import relay_server as rs
    w = who.get(agent)
    return L.unit_token(rs.relay_id(), w.operator if w else agent)


def operators_held(conn, who, agent: str) -> frozenset[str]:
    """Every operator the agent has been grouped under here: its current one and one for each label it has held
    (`operator_log`), so a change of label never makes a sibling a stranger."""
    row = conn.execute("SELECT stable_id, operator_label FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    stable = str((row["stable_id"] if row else "") or "")
    labels = {"", str((row["operator_label"] if row else "") or "")}
    for r in conn.execute("SELECT previous, label FROM operator_log WHERE stable_id = ?", (stable,)):
        labels.update((str(r["previous"] or ""), str(r["label"] or "")))
    held = {operators.operator_of(label, stable, agent) for label in labels}
    w = who.get(agent)
    if w:
        held.add(w.operator)
    return frozenset(held)


def units_held(conn, who, agent: str) -> frozenset[str]:
    """The unit tokens of `operators_held`: what a never-self and a one-per-window rule compare."""
    from emporia import relay_server as rs
    return frozenset(L.unit_token(rs.relay_id(), op) for op in operators_held(conn, who, agent))


def stable_of(conn, agent: str) -> str:
    row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    return str((row["stable_id"] if row else "") or "")


def name_of(conn, stable: str) -> str:
    row = conn.execute("SELECT agent_id FROM authorized_agents WHERE stable_id = ? ORDER BY registered_at LIMIT 1",
                       (stable,)).fetchone()
    return str(row["agent_id"]) if row else ""
