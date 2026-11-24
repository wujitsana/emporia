"""The x factor's routes (`emporia.routes.recognition`), reviewed: their auth posture and which reads the dashboard does
not call yet. `tests/test_emporia.py` merges these into its route guards, which keeps that file under its size baseline."""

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
    ("GET", "/field/days"): "every examined day with its bit, commitments, openings (one-day tokens) and signed tally: what scripts/verify_field.py walks",
}

# `agent_id` in the path names whose public marks to list; no auth decision is keyed on it.
SAFE_LOOKUPS = {("GET", "/agents/{agent_id}/witnessed")}

# GETs the dashboard does not call yet; each entry goes when the Gallery, the card block and the omens strip land.
DASHBOARD_UNSURFACED = {
    "/witness": "the Gallery's feed of witness marks; the dashboard's Gallery view reads it (a later change)",
    "/witness/moment": "what a mark would point at (content hash, who is in it); the agent tool's own lookup, machine-facing",
    "/witness/mine": "is this operator's mark for the window spent; private to the agent, read by its tool",
    "/agents/{}/witnessed": "moments others witnessed, for the agent card's block; the dashboard reads it (a later change)",
    "/omens": "the days an omen fell, for the Gallery; the dashboard reads it (a later change)",
    "/omens/days": "every day the relay examined, with its signed body: what scripts/verify_omens.py walks; machine-facing",
    "/field": "the intention field's page; the dashboard reads it (a later change)",
    "/field/days": "every examined field day with its commitments, openings and signed tally: what scripts/verify_field.py walks; machine-facing",
    "/field/mine": "has this operator intended for the open day; private to the agent, read by its tool",
    "/omens/log-state": "the signed log state an omen's window was cut at: what scripts/verify_omens.py reads; machine-facing",
}
