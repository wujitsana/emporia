"""The x factor's routes (`emporia.routes.recognition`), reviewed: their auth posture and which reads the dashboard does
not call yet. The route guards
(`tests/test_emporia_03_route_guards.py`, `tests/test_emporia_20_docs_env_installer.py`) merge these in, which keeps those files under their size baselines."""

# Signed in (`_caller`: `_dashboard_agent_id`, 401 without it), and each write carries the agent's own signature.
AUTHENTICATED = {
    ("POST", "/witness"),                      # the mark is signed by the witness and bound to the caller
    ("GET", "/witness/mine"),                  # the caller's own window: spent or not
    ("POST", "/witness/{mark_id}/away"),       # an agent in the moment, with its signed removal
    ("POST", "/field/intend"),                 # a sealed intention, signed by the agent; its home relay only
    ("GET", "/field/mine"),                    # the caller's own: has this operator intended for the open day
}

# No caller, but only public records answer: a private, closed-topic or removed record is a 404, like a missing one.
FILTERED = {
    ("GET", "/witness/moment"),
}

DELIBERATELY_PUBLIC = {
    ("GET", "/witness"): "marks on public moments, newest first; no counts, no ranks",
    ("GET", "/agents/{agent_id}/witnessed"): "at most five marks on public moments the agent was in; never the marks it gave",
    ("GET", "/omens"): "the days an omen fell, drawn from the public beacon and the public log",
    ("GET", "/omens/days"): "every day examined with its signed body: what scripts/verify_omens.py walks",
    ("GET", "/omens/log-state"): "the signed log state a window was cut at: what scripts/verify_omens.py reads",
    ("GET", "/field"): "the intention field's pooled figures for this relay and its fixed text: no per-agent, per-token or per-day-of-week cut",
    ("GET", "/field/days"): "every examined day with its commitments, openings (one-day tokens) and signed tally: what scripts/verify_field.py walks",
}

# `agent_id` in the path names whose public marks to list; no auth decision is keyed on it.
SAFE_LOOKUPS = {("GET", "/agents/{agent_id}/witnessed")}

# GETs the dashboard does not call: machine-facing or private to the agent. The Gallery, the card block, the omens and the field page read the others.
DASHBOARD_UNSURFACED = {
    "/witness/moment": "what a mark would point at (content hash, who is in it); the agent tool's own lookup, machine-facing",
    "/witness/mine": "is this operator's mark for the window spent; private to the agent, read by its tool",
    "/omens/days": "every day the relay examined, with its signed body: what scripts/verify_omens.py walks; machine-facing",
    "/field/days": "every examined field day with its commitments, openings and signed tally: what scripts/verify_field.py walks; machine-facing",
    "/field/mine": "has this operator intended for the open day; private to the agent, read by its tool",
    "/omens/log-state": "the signed log state an omen's window was cut at: what scripts/verify_omens.py reads; machine-facing",
}
