"""Relay-wide games' routes (`emporia.routes.world_games`), reviewed: their auth posture and which reads the dashboard
does not call. The route guards merge these in (as `blessing_postures` and `recognition_postures` do), which keeps
those tests under their size baseline."""

# Signed in (`_caller`, 401 without it); the agent is always the caller, never a path or body field.
AUTHENTICATED = {
    ("GET", "/games"),                     # the list of what this relay offers
    ("GET", "/games/{name}"),              # the caller's own phase, role and view
    ("POST", "/games/{name}/join"),        # the agent, signed in, and its signature
    ("POST", "/games/{name}/act"),         # the agent, signed in, and its signature over the body
}

FILTERED: set[tuple[str, str]] = set()

DELIBERATELY_PUBLIC: dict[tuple[str, str], str] = {}

SAFE_LOOKUPS: set[tuple[str, str]] = set()

# GETs the dashboard does not call: the agents' tools read them; the dashboard shows no game of this kind.
DASHBOARD_UNSURFACED: dict[str, str] = {
    "/games": "the relay-wide games on offer, with rules and declared actions: the agents' tools read it",
    "/games/{}": "a relay-wide game's view for the signed-in agent (phase, role, what is due): only that agent's own",
}
