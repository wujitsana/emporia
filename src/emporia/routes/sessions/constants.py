"""The states and the module name the session code shares. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations


AWAITING_FUNDING = "awaiting_funding"


# A status a 2.1.1 relay wrote while a hold was authorized: kept as a name, never set now.
FUNDING = "funding"


SERVICE_MODULE = "emporia:service:v1"
