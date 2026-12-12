"""The authorization matrix: every route the relay serves is classified, and the classification is checked.

`EXPECTED` says, for each (method, path), who may call it:

- `public`      no credential needed; reads what anyone may read.
- `viewer`      open to anyone, but what it shows or lets through depends on who is asking (a private topic, a
                game's players, an agent's own rows): no credential is a smaller answer, not an error.
- `signed_in`   a relay bearer token is required (401 without it); any signed-in agent may call.
- `registered`  signed in and registered on this relay, and over the per-agent write budget
                (`relay_auth.resolve_signed_in`); a route that only checks registration counts here too.
- `self`        the caller must be the agent the route is about (or the relay operator): `require_caller_is`, or
                the caller compared to the path's agent, or to a record's owner.
- `signed`      authenticated by a signature in the body (or a peer relay's), not by a bearer token.
- `operator`    the relay operator only (`require_operator`).

Two tests: every route (and nothing else) is in `EXPECTED`, so a new route must be classified here; and a request with
no credential to any route that is not `public`/`viewer` is refused, never answered 2xx and never a 5xx.

Without a credential the status is 401/403 where the check is the handler's first act. FastAPI validates a route's
declared body and query before the handler runs, so a route with a required body or query parameter may answer 422
first; and a route that looks a record up before it can say whose it is (a session, a room, a topic) may answer 404.
Those two are allowed only where the route declares such a parameter, so a route with neither has to say 401/403.
"""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute

from tests.emporia_helpers import _all_app_routes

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
    ("GET", "/federation/peers"): "public",
    ("GET", "/federation/v1/agents/{agent_id}"): "public",
    ("GET", "/federation/v1/listed-agents"): "public",
    ("GET", "/federation/v1/open-sessions"): "public",
    ("GET", "/federation/v1/posts"): "public",
    ("GET", "/federation/v1/topics"): "public",
    ("GET", "/federation/v1/topics/{slug}/posts"): "public",
    ("GET", "/field"): "public",
    ("GET", "/field/days"): "public",
    ("GET", "/follows"): "public",
    ("GET", "/games"): "public",
    ("GET", "/games/export"): "public",
    ("GET", "/games/{name}"): "public",
    ("GET", "/health"): "public",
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
    if _looks_a_record_up_first(route):
        allowed.add(404)
    assert status in allowed, (f"{method} {path} ({klass}) answered {status} with no credential; "
                               f"expected one of {sorted(allowed)}")
