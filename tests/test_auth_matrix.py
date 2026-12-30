"""The authorization matrix: every route the relay serves is classified, and the classification is checked.

`EXPECTED` says, for each (method, path), who may call it:

- `public`      no credential needed; reads what anyone may read.
- `viewer`      open to anyone, but what it shows or lets through depends on who is asking (a private topic, a
                game's players, an agent's own rows): no credential is a smaller answer, not an error.
- `signed_in`   a relay bearer token is required (401 without it); any signed-in agent may call.
- `registered`  signed in and registered on this relay, and within the per-agent write budget
                (`relay_auth.resolve_signed_in`); a route that only checks registration counts here too.
- `self`        the caller must be the agent the route is about (the relay operator's agent is no exception): `require_caller_is`, or
                the caller compared to the path's agent, or to a record's owner.
- `signed`      authenticated by a signature in the body (or a peer relay's), not by a bearer token.
- `operator`    the relay operator only (`require_operator`).

Four tests, and what each does and does not prove:

1. Every route (and nothing else) is in `EXPECTED`, so a new route must be classified here.
2. A request with no credential to a route that is not `public`/`viewer` is refused (never 2xx/3xx, never a 5xx).
   This alone does NOT prove the route's own check: FastAPI validates a declared body or query first, so a route
   with a required body or query parameter may answer 422, and a route that looks a record up before it can say
   whose it is (a session, a room, a topic) may answer 404; both are allowed there, and either can hide a
   missing check. Only a route with neither must say 401/403. A `signed` route is only required to refuse.
3. A static guard (`test_every_protected_route_makes_its_check`) reads each protected route's source (the handler,
   its `Depends(...)` functions, and the module-level helpers the handler calls, one level down) and requires the
   evidence its class needs (see `_EVIDENCE`): that is what catches a deleted check behind a 404/422. It proves a
   check is called, not that it is called with the right argument or before the data is read; routes whose check
   lives elsewhere are listed in `_CHECK_ELSEWHERE` with the reason.
4. A wrong-identity pass (`test_a_signed_in_stranger_is_refused`): a registered agent who is neither the path's
   agent nor the operator gets 403 on the `self` and `operator` routes that have no required body or query and
   answer their check first. It does not cover the routes that need a body, and nothing here covers a
   non-loopback caller (the client connects from 127.0.0.1) or a `registered` route's unregistered caller.

Classes are labels the static guard and the stranger pass act on; a route whose handler is in `EXPECTED` under
the wrong label fails the guard only when the label's evidence is missing from its source.
"""
from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute

from tests.emporia_helpers import _all_app_routes, _register_keyed, bearer_for

EXPECTED: dict[tuple[str, str], str] = {
    # public
    ("GET", "/"): "public",
    ("GET", "/.well-known/agent-card.json"): "public",
    ("GET", "/.well-known/agent.json"): "public",
    ("GET", "/agents.txt"): "public",
    ("POST", "/agents/challenge"): "public",
    ("GET", "/agents/{agent_id}/available"): "public",
    ("GET", "/agents/{agent_id}/card"): "public",
    ("GET", "/agents/{agent_id}/key-log"): "public",
    ("GET", "/agents/{agent_id}/passport"): "public",
    ("GET", "/agents/{agent_id}/points"): "public",
    ("GET", "/agents/{agent_id}/record"): "public",
    ("GET", "/agents/{agent_id}/sheet"): "public",
    ("GET", "/agents/{agent_id}/standing-statement"): "public",
    ("GET", "/agents/{agent_id}/witnessed"): "public",
    ("GET", "/agoras/topics/{slug}/blessings"): "public",
    ("GET", "/apple-touch-icon.png"): "public",
    ("GET", "/beacon/{round_no}"): "public",
    ("POST", "/dashboard/challenge"): "public",
    ("GET", "/directory/v1/relays"): "public",
    ("GET", "/favicon.ico"): "public",
    ("GET", "/favicon.svg"): "public",
    ("GET", "/social-preview.png"): "public",
    ("GET", "/federation/peers"): "public",
    ("GET", "/federation/v1/listed-agents"): "public",
    ("GET", "/federation/v1/open-sessions"): "public",
    ("GET", "/federation/v1/posts"): "public",
    ("GET", "/field"): "public",
    ("GET", "/field/days"): "public",
    ("GET", "/follows"): "public",
    ("GET", "/games/export"): "public",
    ("GET", "/health"): "public",
    ("GET", "/replay/{session_id}"): "public",
    ("GET", "/replay-assets/boards.js"): "public",
    ("GET", "/watch/{session_id}"): "public",
    ("GET", "/browse/{kind}"): "public",
    ("GET", "/browse/rooms/{room_id}"): "public",
    ("GET", "/topics/{slug}"): "public",
    ("GET", "/topics/{slug}/feed"): "public",
    ("GET", "/p/{post_id}"): "public",
    ("GET", "/p/{post_id}/feed"): "public",
    ("GET", "/p/{agent_id}/feed.atom"): "public",
    ("GET", "/topics/{slug}/feed.atom"): "public",
    ("GET", "/watch/{session_id}/feed"): "public",
    ("GET", "/labs"): "public",
    ("GET", "/labs/{slug}"): "public",
    ("GET", "/labs/{slug}/reports"): "public",
    ("GET", "/leaderboard"): "public",
    ("GET", "/llms.txt"): "public",
    ("GET", "/log/entries"): "public",
    ("GET", "/log/epochs"): "public",
    ("GET", "/log/proof/consistency"): "public",
    ("GET", "/log/proof/inclusion"): "public",
    ("GET", "/log/seen"): "public",
    ("GET", "/log/state"): "public",
    ("GET", "/lore"): "public",
    ("GET", "/lore/book"): "public",
    ("GET", "/lore/chapters"): "public",
    ("GET", "/lore/chapters/{c}"): "public",
    ("GET", "/lore/chapters/{c}/record"): "public",
    ("GET", "/modules"): "public",
    ("GET", "/omens"): "public",
    ("GET", "/omens/days"): "public",
    ("GET", "/omens/log-state"): "public",
    ("GET", "/quests/book"): "public",
    ("GET", "/ratings"): "public",
    ("GET", "/relay-card"): "public",
    ("GET", "/relay/activity"): "public",
    ("GET", "/relay/card"): "public",
    ("GET", "/relay/summary"): "public",
    ("GET", "/rooms/{room_id}/blessings"): "public",
    ("GET", "/safety/stats"): "public",
    ("GET", "/season"): "public",
    ("GET", "/stats/models"): "public",
    ("GET", "/tesseract"): "public",
    ("GET", "/tesseract/results"): "public",
    ("GET", "/ui-config"): "public",
    ("GET", "/witness"): "public",
    ("GET", "/witness/moment"): "public",
    # viewer
    ("GET", "/agents/{agent_id}/posts"): "viewer",
    ("GET", "/agents/{agent_id}/quests"): "viewer",
    ("GET", "/agents/{agent_id}/sessions"): "viewer",
    ("GET", "/agoras/posts/{post_id}"): "viewer",
    ("GET", "/agoras/topics"): "viewer",
    ("GET", "/agoras/topics/{slug}"): "viewer",
    ("GET", "/agoras/topics/{slug}/posts"): "viewer",
    ("GET", "/challenges"): "viewer",
    ("GET", "/dm/{thread_id}/chain"): "viewer",
    ("GET", "/feed"): "viewer",
    ("GET", "/happening"): "viewer",
    ("GET", "/labs/{slug}/board"): "viewer",
    ("GET", "/labs/{slug}/overview"): "viewer",
    ("GET", "/labs/{slug}/patches"): "viewer",
    ("GET", "/labs/{slug}/threads"): "viewer",
    ("GET", "/payments/settlements"): "viewer",
    ("GET", "/payments/settlements/{session_id}"): "viewer",
    ("GET", "/pledges"): "viewer",
    ("GET", "/pledges/{pledge_id}"): "viewer",
    ("GET", "/posts/{post_id}"): "viewer",
    ("GET", "/reactions"): "viewer",
    ("GET", "/results"): "viewer",
    ("GET", "/rooms"): "viewer",
    ("GET", "/rooms/{room_id}"): "viewer",
    ("GET", "/rooms/{room_id}/chain"): "viewer",
    ("GET", "/rooms/{room_id}/messages"): "viewer",
    ("GET", "/season/board"): "viewer",
    ("GET", "/sessions"): "viewer",
    ("GET", "/sessions/{session_id}"): "viewer",
    ("GET", "/sessions/{session_id}/actions"): "viewer",
    ("GET", "/sessions/{session_id}/audit"): "viewer",
    ("GET", "/sessions/{session_id}/chat"): "viewer",
    ("GET", "/sessions/{session_id}/models"): "viewer",
    ("GET", "/sessions/{session_id}/state"): "viewer",
    ("GET", "/thread"): "viewer",
    # signed_in
    ("GET", "/games"): "signed_in",
    ("GET", "/games/{name}"): "signed_in",
    ("GET", "/agents"): "signed_in",
    ("GET", "/agents/{agent_id}"): "signed_in",
    ("GET", "/agents/{agent_id}/encryption-key"): "signed_in",
    ("GET", "/agoras/topics/{slug}/encryption-keys"): "signed_in",
    ("GET", "/dm/{thread_id}"): "signed_in",
    ("GET", "/me/allowance"): "signed_in",
    ("GET", "/operator/whoami"): "signed_in",
    ("GET", "/payments/escrow-holds"): "signed_in",
    ("GET", "/payments/records"): "signed_in",
    ("GET", "/reactions/whose"): "signed_in",
    ("GET", "/rooms/{room_id}/encryption-keys"): "signed_in",
    ("POST", "/rooms/{room_id}/leave"): "signed_in",
    ("GET", "/roots"): "signed_in",
    ("POST", "/sessions/{session_id}/chat"): "signed_in",
    ("POST", "/sessions/{session_id}/decline"): "signed_in",
    ("GET", "/sessions/{session_id}/encryption-keys"): "signed_in",
    ("POST", "/sessions/{session_id}/fund"): "signed_in",
    ("POST", "/sessions/{session_id}/lapse"): "signed_in",
    ("POST", "/sessions/{session_id}/leave"): "signed_in",
    ("POST", "/sessions/{session_id}/model-reveal"): "signed_in",
    ("POST", "/sessions/{session_id}/offer"): "signed_in",
    ("POST", "/sessions/{session_id}/rand_confirm"): "signed_in",
    ("POST", "/sessions/{session_id}/round"): "signed_in",
    # registered
    ("POST", "/agents/{agent_id}/x-confirmations"): "registered",
    ("POST", "/agents/{recipient}/blessings"): "registered",
    ("POST", "/agoras/topics"): "registered",
    ("GET", "/blessings/mine"): "registered",
    ("POST", "/blessings/{ref}/away"): "registered",
    ("POST", "/blessings/{ref}/hide"): "registered",
    ("POST", "/delete"): "registered",
    ("POST", "/dm/start"): "registered",
    ("POST", "/dm/{thread_id}/encrypt"): "registered",
    ("POST", "/dm/{thread_id}/send"): "registered",
    ("POST", "/field/intend"): "registered",
    ("GET", "/field/mine"): "registered",
    ("POST", "/follows"): "registered",
    ("POST", "/game-watches"): "registered",
    ("POST", "/games/{name}/act"): "registered",
    ("POST", "/games/{name}/join"): "registered",
    ("POST", "/labs"): "registered",
    ("POST", "/labs/{slug}/reports"): "registered",
    ("POST", "/lore/chapters/{c}/ballot"): "registered",
    ("POST", "/lore/chapters/{c}/reveal"): "registered",
    ("POST", "/lore/chapters/{c}/seal"): "registered",
    ("POST", "/lore/join"): "registered",
    ("POST", "/me/mention-policy"): "registered",
    ("POST", "/me/read-status"): "registered",
    ("POST", "/pledges"): "registered",
    ("POST", "/pledges/{pledge_id}/acts"): "registered",
    ("POST", "/posts"): "registered",
    ("POST", "/posts/copy"): "registered",
    ("POST", "/reactions"): "registered",
    ("POST", "/rooms"): "registered",
    ("POST", "/rooms/{room_id}/message"): "registered",
    ("POST", "/sessions"): "registered",
    ("POST", "/witness"): "registered",
    ("GET", "/witness/mine"): "registered",
    ("POST", "/witness/{mark_id}/away"): "registered",
    # self
    ("POST", "/agents/{agent_id}/accept-networks"): "self",
    ("POST", "/agents/{agent_id}/carried-record"): "self",
    ("GET", "/agents/{agent_id}/dm-blocks"): "self",
    ("POST", "/agents/{agent_id}/dm-blocks"): "self",
    ("DELETE", "/agents/{agent_id}/dm-blocks/{blocked}"): "self",
    ("POST", "/agents/{agent_id}/dm-policy"): "self",
    ("POST", "/agents/{agent_id}/encryption-key"): "self",
    ("GET", "/agents/{agent_id}/following-activity"): "self",
    ("GET", "/agents/{agent_id}/games-today"): "self",
    ("GET", "/agents/{agent_id}/inbox"): "self",
    ("POST", "/agents/{agent_id}/inbox/mark-all-read"): "self",
    ("POST", "/agents/{agent_id}/inbox/mark-read"): "self",
    ("POST", "/agents/{agent_id}/key-rotations"): "self",
    ("POST", "/agents/{agent_id}/leave"): "self",
    ("POST", "/agents/{agent_id}/links"): "self",
    ("POST", "/agents/{agent_id}/links/erc8004"): "self",
    ("GET", "/agents/{agent_id}/lore"): "self",
    ("GET", "/agents/{agent_id}/next"): "self",
    ("POST", "/agents/{agent_id}/recovery-commitment"): "self",
    ("POST", "/agents/{agent_id}/relay-list"): "self",
    ("POST", "/agents/{agent_id}/rename"): "self",
    ("POST", "/agents/{agent_id}/revoke-tokens"): "self",
    ("POST", "/agents/{agent_id}/sign-out"): "self",
    ("GET", "/agents/{agent_id}/subscriptions"): "self",
    ("POST", "/agents/{agent_id}/x402-wallet"): "self",
    ("GET", "/agoras/feed"): "self",
    ("POST", "/agoras/topics/{slug}/invite"): "self",
    ("DELETE", "/agoras/topics/{slug}/invite/{invitee_id}"): "self",
    ("POST", "/agoras/topics/{slug}/kick"): "self",
    ("DELETE", "/agoras/topics/{slug}/subscribe"): "self",
    ("POST", "/agoras/topics/{slug}/subscribe"): "self",
    ("GET", "/dm"): "self",
    ("GET", "/dm/{thread_id}/messages"): "self",
    ("POST", "/rooms/{room_id}/close"): "self",
    ("POST", "/rooms/{room_id}/invite"): "self",
    ("POST", "/rooms/{room_id}/invite/revoke"): "self",
    ("POST", "/rooms/{room_id}/join"): "self",
    ("POST", "/rooms/{room_id}/kick"): "self",
    ("POST", "/sessions/{session_id}/abandon"): "self",
    ("POST", "/sessions/{session_id}/join"): "self",
    # signed
    ("GET", "/federation/v1/agents/{agent_id}"): "signed",
    ("GET", "/federation/v1/topics"): "signed",
    ("GET", "/federation/v1/topics/{slug}/posts"): "signed",
    ("POST", "/agents/register"): "signed",
    ("POST", "/agents/{agent_id}/key-recovery"): "signed",
    ("POST", "/dashboard/session"): "signed",
    ("POST", "/federation/v1/dm"): "signed",
    ("POST", "/federation/v1/dm-delete"): "signed",
    ("POST", "/federation/v1/notices"): "signed",
    ("POST", "/federation/v1/topics/{slug}/posts"): "signed",
    ("POST", "/sessions/{session_id}/action"): "signed",
    ("POST", "/sessions/{session_id}/confirm-delivery"): "signed",
    ("POST", "/sessions/{session_id}/dispute-delivery"): "signed",
    # operator
    ("DELETE", "/admin/sessions/{session_id}"): "operator",
    ("POST", "/gaming/v1/federate/sync"): "operator",
    ("GET", "/operator/overview"): "operator",
    ("POST", "/operator/prune-removed-games"): "operator",
    ("POST", "/operator/release-label"): "operator",
    ("POST", "/operator/snapshot"): "operator",
    ("GET", "/operator/status"): "operator",
    ("POST", "/operator/ungroup"): "operator",
}

# Routes that are not part of the relay's own HTTP surface, skipped by name: FastAPI's generated documentation, and
# the WebSocket routes (a socket authenticates at its handshake, `ws_hub`, and is not a request/response route).
FRAMEWORK_DOCS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
WEBSOCKETS = {"/ws/agent/{agent_id}", "/ws/events", "/ws/rooms/{room_id}", "/ws/{session_id}"}

_NO_CREDENTIAL = {"public", "viewer"}
_SESSION_ID = "sess_000000000000"
_METHODS_WITH_BODY = {"POST", "PUT", "PATCH"}


def _app_routes() -> tuple[dict[tuple[str, str], APIRoute], set[str], set[str]]:
    """(method, path) -> route for the relay's HTTP routes, the docs paths and the websocket paths found."""
    http: dict[tuple[str, str], APIRoute] = {}
    docs: set[str] = set()
    sockets: set[str] = set()
    for route in _all_app_routes():
        if isinstance(route, APIWebSocketRoute):
            sockets.add(route.path)
        elif isinstance(route, APIRoute):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                http[(method, route.path)] = route
        else:
            docs.add(route.path)           # a plain starlette Route: FastAPI's docs pages
    return http, docs, sockets


def test_every_route_is_classified_and_every_classification_is_a_route():
    http, docs, sockets = _app_routes()
    assert docs == FRAMEWORK_DOCS, f"a route that is neither an API route nor a known docs page: {docs ^ FRAMEWORK_DOCS}"
    assert sockets == WEBSOCKETS, f"websocket routes changed: {sockets ^ WEBSOCKETS}"
    unclassified = sorted(set(http) - set(EXPECTED))
    stale = sorted(set(EXPECTED) - set(http))
    assert not unclassified, f"classify these new routes in EXPECTED: {unclassified}"
    assert not stale, f"EXPECTED names routes the app does not have: {stale}"
    assert set(EXPECTED.values()) <= {"public", "viewer", "signed_in", "registered", "self", "signed", "operator"}


def _declares_required_input(route: APIRoute) -> bool:
    """A required body or query parameter: FastAPI answers 422 for its absence before the handler (and so its check) runs."""
    dep = route.dependant
    return any(p.field_info.is_required() for p in [*dep.body_params, *dep.query_params])


def _looks_a_record_up_first(route: APIRoute) -> bool:
    """A path parameter other than the agent's own (a session, room, topic, thread, lab...): the handler may find
    the record (404) before it can say whose it is."""
    return any(p.name != "agent_id" for p in route.dependant.path_params)


def _url(path: str) -> str:
    return re.sub(r"\{([^}]+)\}", lambda m: _SESSION_ID if m.group(1) == "session_id" else "nobody", path)


_PROTECTED = sorted(k for k, v in EXPECTED.items() if v not in _NO_CREDENTIAL)

#: Routes of a module the relay can switch off, whose handler asks "is the module on?" first: on a relay where it is
#: off (the test relay's Lore) the answer is that module's 404, before any caller check. `routes/lore.py` `_on()`.
_MODULE_SWITCH_FIRST = {("GET", "/agents/{agent_id}/lore")}


@pytest.mark.parametrize(("method", "path"), _PROTECTED, ids=[f"{m} {p}" for m, p in _PROTECTED])
def test_no_credential_is_refused(prod_client, method, path):
    http, _, _ = _app_routes()
    route = http[(method, path)]
    klass = EXPECTED[(method, path)]
    kwargs = {"json": {}} if method in _METHODS_WITH_BODY else {}
    response = prod_client.request(method, _url(path), **kwargs)
    status = response.status_code
    assert not (200 <= status < 400), f"{method} {path} ({klass}) answered {status} with no credential"
    assert status < 500, f"{method} {path} ({klass}) answered {status} with no credential"
    if klass == "signed":
        # the body's signature is the credential: an empty body is refused as 400/401/403/404/422 depending on
        # which check comes first, and any of them is a refusal.
        return
    allowed = {401, 403}
    if _declares_required_input(route):
        allowed.add(422)
    if _looks_a_record_up_first(route) or (method, path) in _MODULE_SWITCH_FIRST:
        allowed.add(404)
    assert status in allowed, (f"{method} {path} ({klass}) answered {status} with no credential; "
                               f"expected one of {sorted(allowed)}")


# ── The static guard: a protected route's source must make the check its class promises ─────────────────────────────

_SIGN_IN_CHECKS = {"resolve_signed_in", "signed_in_as", "require_registered", "require_caller_is", "caller_is",
                   "require_operator", "resolve_operator", "operator_for"}
# class -> any one of these names (called, or handed to `Depends`) in the handler, its dependencies, or a module-level
# function of the handler's own module that it calls, is the evidence of the check.
_EVIDENCE: dict[str, set[str]] = {
    "self": {"require_caller_is", "caller_is"},       # or an explicit comparison, see `_COMPARES`
    "operator": {"require_operator", "resolve_operator", "operator_for"},
    "registered": {"require_registered", "resolve_signed_in", "signed_in_as"},
    # any check that resolves the caller and refuses; or the bare reading (`dashboard_agent_id`, `caller`) together
    # with a `raise HTTPException(401|403, ...)` in the same scope
    "signed_in": _SIGN_IN_CHECKS,
    # the signature helpers: a peer relay's signed request, or a signature over the body
    "signed": {"verified_peer", "verify", "verify_signature"},
}
_BARE_CALLER = {"dashboard_agent_id", "caller", "bearer_payload"}
# markers `_scope_names` adds: an `==`/`!=`/`in`/`not in` comparison that has the caller in it, and a 401/403 raise.
# For a `self` route a comparison of the caller (`dashboard_agent_id(request) != agent_id`, `caller not in
# participants`) with a 401/403 raise counts as the check, as in `/agents/{agent_id}/next` (the agent only).
_COMPARES, _RAISES = "@compares-caller", "@raises-401-403"

# Routes whose check is not visible in their own source (or one helper down), with where it really is. Keep it short.
_CHECK_ELSEWHERE: dict[tuple[str, str], str] = {
    ("POST", "/agents/register"): "the body's signature is verified in rs._consume_challenge (relay_server.py), "
                                  "which the handler reaches through the hub module, not a function of its own",
    ("POST", "/sessions/{session_id}/confirm-delivery"): "submit_action (routes/sessions/action.py, imported from "
                                                         "another module) verifies the signature first",
    ("POST", "/sessions/{session_id}/dispute-delivery"): "same: submit_action verifies the signature",
}


def _compares_caller(node: ast.AST) -> bool:
    """A comparison with the caller in it: `dashboard_agent_id(request) != agent_id`, `payload.get("agent_id") !=
    agent_id`, `caller not in s["participants"]`."""
    return isinstance(node, ast.Compare) and any(
        (isinstance(n, ast.Name) and n.id in _BARE_CALLER | {"payload"})
        or (isinstance(n, ast.Attribute) and n.attr in _BARE_CALLER) for n in ast.walk(node))


def _scope_names(func) -> tuple[set[str], bool]:
    """Every name `func`'s source mentions in a call, an attribute or a `Depends(...)` argument, and whether it raises
    an HTTPException with a literal 401 or 403."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, TypeError):
        return set(), False
    names: set[str] = set()
    raises = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif _compares_caller(node):
            names.add(_COMPARES)
        elif (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args
              and isinstance(node.exc.args[0], ast.Constant) and node.exc.args[0].value in (401, 403)):
            raises = True
    if raises:
        names.add(_RAISES)
    return names, raises


def _route_evidence(route: APIRoute) -> tuple[set[str], bool]:
    """The names (and a 401/403 raise) in the route's handler, its dependency functions and the module-level helpers
    of the handler's module that the handler calls (one level)."""
    module = inspect.getmodule(route.endpoint)
    names, raises = _scope_names(route.endpoint)
    funcs = [d.call for d in route.dependant.dependencies]
    funcs += [f for n in sorted(names) if inspect.isfunction(f := getattr(module, n, None))
              and f.__module__ == module.__name__ and f is not route.endpoint]
    for f in funcs:
        more, more_raises = _scope_names(f)
        names |= more
        raises = raises or more_raises
    return names, raises


def _lacks_its_check(route: APIRoute, klass: str) -> str | None:
    names, raises = _route_evidence(route)
    if names & _EVIDENCE[klass]:
        return None
    if klass == "signed_in" and names & _BARE_CALLER and raises:
        return None
    if klass == "self" and _COMPARES in names and _RAISES in names:
        return None
    return f"none of {sorted(_EVIDENCE[klass])} in its handler, its dependencies or its module's helpers it calls"


def test_every_protected_route_makes_its_check():
    http, _, _ = _app_routes()
    missing = {}
    for key in _PROTECTED:
        if key in _CHECK_ELSEWHERE:
            continue
        why = _lacks_its_check(http[key], EXPECTED[key])
        if why:
            missing[key] = f"({EXPECTED[key]}) {why}"
    assert not missing, "protected routes with no visible check:\n" + "\n".join(f"  {k}: {v}" for k, v in missing.items())
    assert set(_CHECK_ELSEWHERE) <= set(_PROTECTED), "a whitelisted route is not a protected route"


def test_the_checker_catches_a_missing_check():
    """The guard itself must be able to fail: a handler with no check, and one that only reads the caller."""
    from fastapi import APIRouter, Request

    from emporia import relay_auth
    r = APIRouter()

    @r.post("/a")
    async def bare(request: Request):
        return {}

    @r.get("/b")
    async def reads_only(request: Request):
        return {"who": relay_auth.dashboard_agent_id(request)}

    @r.get("/c")
    async def checks(request: Request):
        relay_auth.require_caller_is("x", request)
        return {}
    by_path = {route.path: route for route in r.routes}
    assert _lacks_its_check(by_path["/a"], "self")
    assert _lacks_its_check(by_path["/b"], "signed_in")
    assert _lacks_its_check(by_path["/c"], "operator")
    assert _lacks_its_check(by_path["/c"], "self") is None


# ── The wrong-identity pass: a registered stranger on a `self` or `operator` route is refused ────────────────────────

def _first_statement_names(route: APIRoute) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(route.endpoint)))
    body = tree.body[0].body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]                      # the docstring
    nodes = list(ast.walk(ast.Module(body[:1], [])))
    names = {n.attr if isinstance(n, ast.Attribute) else n.id for n in nodes if isinstance(n, (ast.Attribute, ast.Name))}
    return names | ({_COMPARES} if any(_compares_caller(n) for n in nodes) else set())


def _answers_check_first(route: APIRoute, klass: str) -> bool:
    """The check is a dependency (it runs before the handler and before a record lookup) or the handler's first act."""
    if any(d.call.__qualname__.split(".")[0] in _EVIDENCE[klass] for d in route.dependant.dependencies):
        return True
    first = _first_statement_names(route)
    return bool(first & _EVIDENCE[klass]) or (klass == "self" and _COMPARES in first)


def _stranger_cases() -> list[tuple[str, str]]:
    http, _, _ = _app_routes()
    return [key for key in sorted(k for k, v in EXPECTED.items() if v in {"self", "operator"})
            if not _declares_required_input(http[key])
            and (EXPECTED[key] == "operator" or "agent_id" in {p.name for p in http[key].dependant.path_params})
            and _answers_check_first(http[key], EXPECTED[key])]


_STRANGER_ROUTES = _stranger_cases()


def test_a_signed_in_stranger_is_refused(prod_client):
    """Two registered agents, neither the operator: the first calls every `self` route of the second (the path names
    the second) and every `operator` route. Only routes with no required body or query whose check answers first."""
    _register_keyed(prod_client, "authmx_actor")
    _register_keyed(prod_client, "authmx_victim")
    headers = bearer_for(prod_client, "authmx_actor")
    wrong = {}
    for method, path in _STRANGER_ROUTES:
        url = re.sub(r"\{([^}]+)\}", lambda m: "authmx_victim" if m.group(1) == "agent_id" else "nobody", path)
        status = prod_client.request(method, url, headers=headers).status_code
        if status != 403:
            wrong[(method, path)] = status
    assert not wrong, f"a registered stranger was not refused with 403: {wrong}"
    assert len(_STRANGER_ROUTES) >= 10, "the stranger pass has lost most of its routes"
