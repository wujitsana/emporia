"""Who is calling: the relay's one home for reading a request's credential and for the checks every route makes.

The hub (`relay_server`) used to decide who a request speaks for, and ~90 route handlers called its private
checks (`rs._require_caller_is`, `rs._require_registered`, ...) while five routers each kept a near-copy of the
same `_caller`. They live here now, as plain functions and as FastAPI dependencies (`Depends(relay_auth.caller)`).

Read each name through the module (`relay_auth.dashboard_agent_id(request)`), never `from ... import`, so a test
patches one binding. `relay_server` keeps read-only aliases of the moved names for outside code; patch them here
(assigning to an alias changes nothing, and a test guard refuses it). One exception: a `Depends(relay_auth.caller)`
holds the function object it was given at import, so patching `relay_auth.caller` does not reach the routes; patch
`relay_auth.dashboard_agent_id` (which `caller` calls) or use `app.dependency_overrides`.

Three things still live in the hub, because they hold its in-memory state, and are reached lazily (`_hub()`):
the token decoder (`_jwt_decode`: the relay's JWT secret, the session floors, the revocation sets), the relay's
and the operator's identity (`relay_id`, `_relay_operator_id`, `operator_stable_id`) and the per-agent write
throttle (`_enforce_agent_rate_limit`); the agent registry is read from `agent_registry` directly. The lazy import is inside each function, so this
module imports nothing from the relay at load.

A dependency runs before FastAPI reports a bad body or query (422), and before anything a handler does first. Use
one only where the check is the handler's first act and nothing it declares can fail validation; otherwise call the
plain function (`resolve_signed_in`, `require_caller_is`, `require_operator`) at the point in the handler where the
check always sat. The dependencies are `async` so they run on the event loop, as the in-handler calls did.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request

from emporia import agent_registry, relay_state


def _hub() -> Any:
    from emporia import relay_server
    return relay_server


# ── Reading the credential ────────────────────────────────────────────────────

def token_agent(payload: dict | None) -> str | None:
    """The agent a verified token speaks for, or None. A token is for this relay and carries the agent's
    **stable id**: it is refused when the name now belongs to another key (the agent was renamed or left
    and someone else registered the name), or when it names no stable id at all."""
    if not payload or payload.get("relay_id") != _hub().relay_id():
        return None
    agent_id = payload.get("agent_id") or None
    if not agent_id:
        return None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT stable_id, is_active FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
    if row is None or not row["is_active"]:
        return None  # removed, left or never registered: the token no longer speaks for anyone
    if not payload.get("stable_id") or payload["stable_id"] != row["stable_id"]:
        return None
    return agent_id


def bearer_payload(request: Request) -> dict | None:
    """The verified token claims of the request's bearer credential (as `dashboard_agent_id` reads it)."""
    for name in ("authorization", "x-emporia-authorization"):
        auth = request.headers.get(name, "")
        if auth.startswith("Bearer "):
            payload = _hub()._jwt_decode(auth[7:])
            if token_agent(payload):
                return payload
    return None


def dashboard_agent_id(request: Request) -> str | None:
    """
    Resolve the requesting agent for dashboard REST calls.

    Trust model (P261: a bearer token, nothing else):
      - Authorization: Bearer <jwt>                → verified via HMAC-SHA256 JWT
      - X-Emporia-Authorization: Bearer <jwt>      → the same, when Authorization
                                                     carries a payment (P95)
      - anything else                              → None (unauthenticated)

    P95: a paying request has two things to say — who is paying and with what —
    and they used to share one header. `Authorization: Payment <spt>` displaced
    the identity bearer, so a remote agent paying with an SPT could not also
    prove who it was. Every route that must know the payer (funding a
    purchase) 401'd for any agent not co-located with the relay. The identity now
    has its own header when the payment needs that one.

    Read once per HTTP request: a route and the helpers it calls ask again, and the answer is kept in the request's
    scope (a token cannot change within one request).
    """
    scope = getattr(request, "scope", None)
    if not (isinstance(scope, dict) and scope.get("type") == "http"):
        scope = None                       # (a socket's scope lasts the whole connection: never kept there)
    if scope is not None and _CALLER in scope:
        return scope[_CALLER]
    agent = None
    for name in ("authorization", "x-emporia-authorization"):
        auth = request.headers.get(name, "")
        if auth.startswith("Bearer "):
            if agent := token_agent(_hub()._jwt_decode(auth[7:])):
                break
    if scope is not None:
        scope[_CALLER] = agent
    return agent


_CALLER = "emporia.caller"      # the request scope's key for dashboard_agent_id's answer


# ── The checks ────────────────────────────────────────────────────────────────

def require_registered(agent_id: str) -> None:
    """Raise 403 if agent_id is not registered.

    Read endpoints are open; all write operations (create/post/join/subscribe/vote/message)
    require prior registration.
    """
    if not agent_registry.AGENT_REGISTRY.is_authorized(agent_id):
        raise HTTPException(403, f"Agent '{agent_id}' not registered on this relay. "
                            "Register first via POST /agents/register or MCP auto-registration.")


def require_caller_is(agent_id: str, request: Request) -> None:
    """Raise 403 unless the authenticated caller is `agent_id`. The relay operator's agent is an agent like any other:
    it never acts as another one, for a read or a write (an operator act has its own check, `require_operator`).

    Guards agent-scoped reads and writes (inbox, subscriptions) whose path carries a bare
    agent_id with no other proof the caller actually controls that identity.
    """
    if not agent_id:       # no agent named: never match an anonymous caller's None
        raise HTTPException(403, "Not authorized to act as an unnamed agent")
    if dashboard_agent_id(request) != agent_id:
        raise HTTPException(403, f"Not authorized to act as '{agent_id}'")


def require_operator(caller: str | None, action: str) -> None:
    """Raise 403 for an operator-only maintenance action, with a reason that
    distinguishes "no relay operator is configured at all" (EMPORIA_OPERATOR_STABLE_ID unset —
    no identity can ever satisfy this check) from "you aren't the configured
    operator" (it is set, but not to your key). N5 review R5 found
    trigger_federation_sync gave the same generic message either way, which reads
    as "authenticate as the right agent" when the real problem — on a default
    install, where EMPORIA_OPERATOR_STABLE_ID is unset — is that the action is unreachable by
    anyone, including whoever would become the operator by setting it.
    """
    hub = _hub()
    owner = hub._relay_operator_id()
    if not hub.operator_stable_id():
        raise HTTPException(
            403,
            f"{action}: no relay operator is configured (EMPORIA_OPERATOR_STABLE_ID unset) — "
            "this action is unavailable on this relay"
        )
    if not caller:   # no credential at all: 401, as every other route answers it
        raise HTTPException(401, f"{action}: authentication required (the relay operator's bearer token)")
    if not owner or caller != owner:
        raise HTTPException(403, f"{action}: relay operator access required")


def enforce_agent_rate_limit(agent_id: str) -> None:
    """The per-agent write throttle (429), kept in the hub with the registry it counts in."""
    _hub()._enforce_agent_rate_limit(agent_id)


# ── Plain functions, for a handler that must make the check at a point of its own ──────────────────────────────────

SIGN_IN = "sign in first"


def resolve_signed_in(request: Request, message: str = SIGN_IN, *, registered: bool = True,
                      rate_limited: bool = True) -> str:
    """The caller's agent id: 401 `message` without a bearer token, then (each when asked) 403 if the agent is
    not registered, then 429 if it is over its write budget — in that order."""
    agent = dashboard_agent_id(request)
    if not agent:
        raise HTTPException(401, message)
    if registered:
        require_registered(agent)
    if rate_limited:
        enforce_agent_rate_limit(agent)
    return agent


def resolve_operator(request: Request, action: str) -> str:
    """The operator's agent id: the checks of `require_operator` on whoever the request's token speaks for."""
    agent = dashboard_agent_id(request)
    require_operator(agent, action)
    return str(agent)


# ── Dependencies (`Depends(...)`): only where the check is the handler's first act, see the module docstring ──────────

async def caller(request: Request) -> str | None:
    """Whoever the request's token speaks for, or None. Requires nothing."""
    return dashboard_agent_id(request)


def signed_in_as(message: str = SIGN_IN, *, registered: bool = True,
                 rate_limited: bool = True) -> Callable[[Request], Awaitable[str]]:
    """A dependency that yields the caller's agent id, 401 `message` without one; `registered` adds the 403 for an
    unregistered agent, `rate_limited` the 429 for one over its write budget."""
    async def dependency(request: Request) -> str:
        return resolve_signed_in(request, message, registered=registered, rate_limited=rate_limited)
    return dependency


def operator_for(action: str) -> Callable[[Request], Awaitable[str]]:
    """A dependency for an operator-only route: yields the operator's agent id or raises `require_operator`'s 401/403."""
    async def dependency(request: Request) -> str:
        return resolve_operator(request, action)
    return dependency


def caller_is(agent_id_param: str = "agent_id") -> Callable[[Request], Awaitable[str]]:
    """A dependency for a route whose path carries the agent (`/agents/{agent_id}/...`): 403 unless the caller is
    that agent. Yields the path's agent id. `agent_id_param` names the path parameter."""
    async def dependency(request: Request) -> str:
        agent_id = request.path_params[agent_id_param]
        require_caller_is(agent_id, request)
        return agent_id
    return dependency
