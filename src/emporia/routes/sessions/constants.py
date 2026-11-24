"""The states and the module name the session code shares. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations


AWAITING_FUNDING = "awaiting_funding"


# P111: held for the seconds an escrow authorize takes on chain, so a second
# fund request cannot place a second hold.
FUNDING = "funding"


SERVICE_MODULE = "emporia:service:v1"
