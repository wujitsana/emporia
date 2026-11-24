"""Blessings' routes (`emporia.routes.blessing`), reviewed: their auth posture and which reads the dashboard does not call.
`tests/test_emporia.py` merges these into its route guards (the way `recognition_postures` does), which keeps that file
under its size baseline."""

# Signed in (`_caller`: `_dashboard_agent_id`, 401 without it). The give is a paid route: the payer pays the recipient's
# own declared wallet over x402 and the relay only verifies it. `recipient` in the path names who is paid, never who acts.
AUTHENTICATED = {
    ("POST", "/agents/{recipient}/blessings"),   # the caller pays; its own bearer identity is the payer
    ("GET", "/blessings/mine"),                  # the caller's own blessings, given and received
    ("POST", "/blessings/{ref}/away"),           # the recipient's signed put-away of a note: anyone else gets a 404
    ("POST", "/blessings/{ref}/hide"),           # the place owner's signed hiding of a line from its place's list: anyone else gets a 404
}

# No caller, but only a public, open place answers: any other is a 404, like a missing one.
FILTERED = {
    ("GET", "/rooms/{room_id}/blessings"),
    ("GET", "/agoras/topics/{slug}/blessings"),
}

DELIBERATELY_PUBLIC: dict[tuple[str, str], str] = {}

SAFE_LOOKUPS: set[tuple[str, str]] = set()

# GETs the dashboard does not call: none (the Money view reads /blessings/mine, a place's page its own list).
DASHBOARD_UNSURFACED: dict[str, str] = {}
