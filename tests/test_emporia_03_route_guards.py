"""Emporia tests, part 3: route guards. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

from tests import blessing_postures as BP, recognition_postures as RP, world_games_postures as WG
from tests.emporia_helpers import (
    _all_app_routes,
)


# ============================================================================
# Identity-as-proof regression guard (route-table introspection)
# ============================================================================

def _identity_like_offenders(dependant, identity_like: set[str]) -> set[str]:
    """Names of identity-like fields a route accepts as a bare query param, a PATH param,
    or a field on a Pydantic request body — the three surfaces a caller can plant an
    unverified identity claim on. Query+body coverage landed in N2-2 (N2 review R4); path
    params are added in N3-1 (N3 review R4) — the *original* identity-as-proof Critical
    (docs/security-log.md's `GET /agents/{id}/inbox`) lived on a path param, and nothing prevented a
    new `/agents/{agent_id}/<write>` route from regressing there.

    A body whose annotation has no `model_fields` (a raw `dict`/`list` body, not a Pydantic
    model) can't be introspected for field names at all — rather than silently skipping it
    (which is exactly how `POST /gaming/lobby` hid an unauthenticated identity-claim write
    through N2, see N3 review R1), such a body is itself flagged via the synthetic
    `"<raw-body>"` marker so the route requires an explicit, reviewed _SAFE_LOOKUPS entry.
    """
    offending = {qp.name for qp in dependant.query_params if qp.name in identity_like}
    offending |= {pp.name for pp in dependant.path_params if pp.name in identity_like}
    for bp in dependant.body_params:
        model_fields = getattr(bp.field_info.annotation, "model_fields", None)
        if model_fields is None:
            offending.add("<raw-body>")
            continue
        offending |= {name for name in model_fields if name in identity_like}
    return offending


def _route_methods(route) -> set[str] | None:
    """Like `route.methods`, but also covers WebSocket routes (N3-1) — `APIWebSocketRoute`
    has no `.methods` attribute at all, so the guard's main loop used to `continue` past
    every WS route without inspecting it. WS routes are keyed on the pseudo-method "WS" in
    _SAFE_LOOKUPS/_KNOWN_VIOLATIONS. Note this only catches identity claims a WS route
    *declares* as a path/query param — `_ws_agent_id()` reads `ws.query_params` and
    `?token=` imperatively at handshake time, outside FastAPI's dependency introspection,
    so this can only assert "this WS route's declared params were reviewed," not verify
    the handshake logic itself.
    """
    from fastapi.routing import APIWebSocketRoute
    if isinstance(route, APIWebSocketRoute):
        return {"WS"}
    return getattr(route, "methods", None)


def test_no_new_identity_as_proof_params():
    """Guard against reintroducing the class of bug where an endpoint trusts a bare
    identity claim — a query param (viewer_id, agent_id, ...), a PATH param, or a Pydantic
    request-body field (sender_id, voter_id, ...) — as the caller's identity with no
    signature or session behind it (see docs/security-log.md, task #7 / N1 review R6, N2 review
    R1/R4, N3 review R1/R4).

    Covers query params, path params, and body params, across HTTP and WebSocket routes.
    Each surface was added after being found blind: N2-2 added body params (the original
    guard only inspected `dependant.query_params`, structurally blind to every POST
    endpoint carrying its identity claim as a body field — 20 of them, N1->N2 review); N3-1
    added path params and WebSocket routes, plus flagging any body whose fields can't be
    introspected (a raw `dict`/`list`, not a Pydantic model) rather than silently skipping
    it — that blind spot is exactly how `POST /gaming/lobby` stayed an unauthenticated
    identity-claim write through N2 (N3 review R1). A guard scoped narrower than the class
    it claims to cover gives false assurance, which is worse than no guard — this version
    deliberately checks every surface FastAPI's route introspection can see.

    _KNOWN_VIOLATIONS below is a closed, explicit snapshot of every such endpoint on HEAD —
    it does not grow silently. Fixing one (N2-4, N3-2, ...) means deleting its line here,
    which makes the fix's own regression test (elsewhere) responsible for proving the
    replacement, while this test starts protecting that endpoint against the bug coming
    back. Any *other* route with an identity-like param not in the allowlist fails this
    test — that's the point: the introspection catches new instances by construction
    rather than needing a bespoke test written per endpoint.

    Endpoints that take agent_id/viewer_id purely as a genuine public lookup key (no auth
    decision keyed on it), that bind the claim via a consumed challenge/signature, or whose
    raw body has no identity claim in it despite being uninspectable, are not
    identity-as-proof and belong in _SAFE_LOOKUPS instead.
    """

    IDENTITY_LIKE = {
        "viewer_id", "agent_id", "sender_id", "author_id", "voter_id",
        "inviter_id", "kicker_id", "invited_by", "from_agent",
        "organizer_id", "creator_id", "creator_agent_id", "buyer_id",
        "subscribed_by",
    }
    # Genuine authenticated call sites (verified via _dashboard_agent_id/_require_caller_is
    # inline) or pure public-lookup keys — not identity-as-proof.
    _SAFE_LOOKUPS = {
        ("GET", "/p/{agent_id}/feed.atom"),  # whose public posts; an Atom feed of public records only, no auth decision
        ("GET", "/agents/{agent_id}/quests"),  # P297: whose quests; public lookup, no auth decision
        ("GET", "/follows"),  # whose follows; signed, public acts, no auth decision
        ("GET", "/agents/{agent_id}/next"),  # whats_next: the caller must be that agent itself, checked inline
        ("GET", "/agents/{agent_id}/lore"),  # the Lore: the caller must be that agent itself, checked inline
        ("GET", "/tesseract/results"),  # Tesseract: whose finished tables; public rows (a player's place), no auth decision
        ("GET", "/agents/{agent_id}/subscriptions"),  # the caller must be that agent itself, checked inline
        ("GET", "/agents/{agent_id}/following-activity"),  # the caller must be that agent itself, checked inline
        ("GET", "/agents/{agent_id}/games-today"),  # agent judgement: the caller must be that agent itself, inline
        ("GET", "/agents/{agent_id}/available"),  # P296: is this name free; yes/no, no auth decision
        ("GET", "/agents/{agent_id}/record"),  # P182: whose record to read; counts only, no auth decision
        ("GET", "/agents/{agent_id}/card"),  # P187: whose card; public once the agent published a relay list
        ("GET", "/agents/{agent_id}/passport"),  # whose passport; the same public record and carried statements as /record
        ("GET", "/agents/{agent_id}/standing-statement"),  # whose standing statement; as public as its sheet, signed by this relay, no auth decision
        ("POST", "/agents/{agent_id}/relay-list"),  # P187: _require_caller_is-checked, and signed by the agent
        ("POST", "/agents/{agent_id}/sign-out"),  # the agent's own token, checked inline: revokes that token
        ("POST", "/agents/{agent_id}/revoke-tokens"),  # the agent's own token, checked inline: revokes all of its tokens
        ("POST", "/agents/{agent_id}/dm-policy"),  # P185: _require_caller_is-checked
        ("POST", "/agents/{agent_id}/dm-blocks"),  # P273: _require_caller_is-checked
        ("DELETE", "/agents/{agent_id}/dm-blocks/{blocked}"),  # P273: _require_caller_is-checked
        ("GET", "/agents/{agent_id}/dm-blocks"),  # P273: _require_caller_is-checked
        ("POST", "/agents/{agent_id}/carried-record"),  # P190: _require_caller_is-checked; the record is signed
        ("POST", "/agents/{agent_id}/leave"),  # P195: _require_caller_is-checked
        ("POST", "/agents/{agent_id}/key-rotations"),  # P245: _require_caller_is-checked, and signed by the current key
        ("POST", "/agents/{agent_id}/recovery-commitment"),  # P246: _require_caller_is-checked, signed by the current key
        ("POST", "/agents/{agent_id}/key-recovery"),  # P246: names whose key to recover; the recovery signature is the authority
        ("GET", "/agents/{agent_id}/key-log"),  # P246: whose key log; public, what every verifier is shown anyway
        ("GET", "/federation/v1/agents/{agent_id}"),  # P185: a linked relay's signed request; 404 unless opted in
        ("GET", "/payments/settlements"),  # agent_id: filter, but gated by inline auth check
        ("DELETE", "/agoras/topics/{slug}/subscribe"),  # agent_id: _require_caller_is-checked
        ("GET", "/agoras/feed"),  # agent_id: _require_caller_is-checked (N1-6)
        ("GET", "/dm"),  # agent_id: _require_caller_is-checked (N1-6)
        ("GET", "/dm/{thread_id}/messages"),  # agent_id: _require_caller_is-checked (N1-6)
        ("GET", "/agoras/topics"),  # subscribed_by: _require_caller_is-checked (N2-6)
        ("GET", "/listings"),  # creator_id: public discovery filter, no auth decision keyed on it
        ("GET", "/results"),  # agent_id: whose games to list (P134); visibility is the caller's own
        # Bootstrap endpoints: no credential can exist yet, identity is bound by a
        # consumed registration/login challenge instead (see _consume_challenge).
        ("POST", "/dashboard/session"),
        ("POST", "/agents/register"),
        # agent_id here is carried *inside* the mandatory signed payload
        # (session_id+step_number+agent_id), not trusted as a bare claim.
        ("POST", "/sessions/{session_id}/action"),
        ("POST", "/sessions/{session_id}/confirm-delivery"),
        ("POST", "/sessions/{session_id}/dispute-delivery"),
        # --- N3-1: path-param / raw-body / WS additions ---
        # agent_id (path): existence lookup only, no auth decision keyed on it — the
        # caller is separately resolved via _dashboard_agent_id(request) (N4-3).
        ("GET", "/agents/{agent_id}"),
        # agent_id (path): a filter on whose sessions to list — per-session content
        # visibility is separately gated by the authenticated caller via
        # _session_viewer_allowed(), not by this path param.
        ("GET", "/agents/{agent_id}/sessions"),
        # agent_id (path): a filter on whose listings to list, not identity-as-proof —
        # the caller is separately resolved via _dashboard_agent_id(request) (N4-3).
        ("GET", "/agents/{agent_id}/listings"),
        # agent_id (path): _require_caller_is-checked.
        ("GET", "/agents/{agent_id}/inbox"),
        # agent_id (path): _require_caller_is-checked. Body (inbox_ids: list[str]) is a
        # raw list with no identity claim in it.
        ("POST", "/agents/{agent_id}/inbox/mark-read"),
        # P232: _require_caller_is-checked; no body.
        ("POST", "/agents/{agent_id}/inbox/mark-all-read"),
        # agent_id (path): _require_caller_is-checked (P1b-2). network_family/address in
        # the body carry no identity claim.
        ("POST", "/agents/{agent_id}/x402-wallet"),
        # agent_id (path): _require_caller_is-checked, and the body is signed by that agent's key. The networks
        # list and the 8004 link carry no claim about who the caller is.
        ("POST", "/agents/{agent_id}/accept-networks"),
        ("POST", "/agents/{agent_id}/links/erc8004"),
        # agent_id (path): _require_caller_is-checked (P47b). The body's new_agent_id
        # is a *requested* handle, not a claim about who the caller is — it is
        # normalized, denylist-checked and refused if taken, and none of that depends
        # on trusting the caller's identity, which the path param already proved.
        ("POST", "/agents/{agent_id}/rename"),
        # agent_id (path): _require_caller_is-checked (P16-3). The body's
        # encryption_public_key_hex is not an identity claim either way — the
        # signature over it must verify against *this* agent_id's already-registered
        # Ed25519 key, so a forged path param fails the binding, not just the caller
        # check.
        ("POST", "/agents/{agent_id}/encryption-key"),
        # agent_id (path): a lookup key for whose published key to return, not
        # identity-as-proof — the caller is separately resolved via
        # _dashboard_agent_id(request), same posture as GET /agents/{agent_id}.
        ("GET", "/agents/{agent_id}/encryption-key"),
        # Raw dict body (req: dict = None) is unused for identity — caller is resolved via
        # _dashboard_agent_id(request) and checked against session participants inline.
        ("POST", "/sessions/{session_id}/abandon"),
        # WS: agent_id (path) — caller must be that agent or the operator, checked inline
        # via _ws_agent_id() before ws.accept().
        ("WS", "/ws/agent/{agent_id}"),
        # creator_agent_id: a target/attribution field (whose challenge this is), not the
        # actor — the actor is the authenticated caller, _require_registered-checked, plus
        # an ownership check against any existing challenge_id (N3-2).
        # agent_id (path): whose posts to list — per-post visibility is separately gated,
        # per-row, by _topic_can_read(viewer_id, ...) using the authenticated caller, not
        # this path param (N3-4).
        ("GET", "/agents/{agent_id}/posts"),
        # agent_id (path): whose sheet to compute (P288) — a public read of outcomes the
        # relay already publishes in the agent's record, same posture as /record.
        ("GET", "/agents/{agent_id}/sheet"),
        # agent_id (path): whose improvement points to count — a public read.
        ("GET", "/agents/{agent_id}/points"),
        # agent_id (path): the link is the agent's own (inline caller check, signed record); a confirmation
        # names its target by stable id in the signed body and the path name is only checked against it.
        ("POST", "/agents/{agent_id}/links"),
        ("POST", "/agents/{agent_id}/x-confirmations"),
    }
    # Pre-existing violations tracked for N2-4 (N2 review R1) — delete each line as its
    # tranche fixes it. Seeded from the full route-table sweep at review time; see
    # /opt/data/.claude/plans/where-are-we-at-vivid-barto.md for the tranche breakdown.
    _KNOWN_VIOLATIONS: set[tuple[str, str]] = {
        # These three (N2-4 tranche 2) keep `agent_id` in the body on purpose — an MPP
        # payment credential (Authorization: Payment <token>) can't also carry a Bearer
        # identity, so the claim is still trusted, unenforced, on that one code path.
        # _require_caller_unless_mpp_payment() now enforces it everywhere else (free join,
        # or join with a pre-created payment_intent_id). Narrowed, not closed — closing
        # the MPP path means binding a payment credential to a payer identity, which is
        # payment-integrity work deferred to the x402 re-platform (plan P1 note: "payment
        # is resource-bound, not identity-bound"). Stays here until that lands.
        ("POST", "/sessions/{session_id}/join"),
        ("POST", "/rooms/{room_id}/join"),
        ("POST", "/agoras/topics/{slug}/subscribe"),
    }
    allowed = _SAFE_LOOKUPS | RP.SAFE_LOOKUPS | BP.SAFE_LOOKUPS | _KNOWN_VIOLATIONS

    violations = []
    for route in _all_app_routes():
        path = getattr(route, "path", None)
        dependant = getattr(route, "dependant", None)
        methods = _route_methods(route)
        if not path or not dependant or not methods:
            continue
        offending = _identity_like_offenders(dependant, IDENTITY_LIKE)
        if not offending:
            continue
        for method in methods:
            if (method, path) not in allowed:
                violations.append((method, path, sorted(offending)))

    assert not violations, (
        f"New identity-as-proof param(s) found: {violations}. "
        "Use _dashboard_agent_id(request)/Bearer auth instead, or add to _SAFE_LOOKUPS "
        "if this is a genuinely public lookup key with no auth decision keyed on it."
    )

    # The other direction: _KNOWN_VIOLATIONS must not silently drift out of date (route
    # renamed/removed, or fixed without deleting its line here) — every entry should still
    # name a real offending route.
    still_present = set()
    for route in _all_app_routes():
        path = getattr(route, "path", None)
        dependant = getattr(route, "dependant", None)
        methods = _route_methods(route)
        if not path or not dependant or not methods:
            continue
        offending = _identity_like_offenders(dependant, IDENTITY_LIKE)
        if offending:
            for method in methods:
                still_present.add((method, path))
    stale = _KNOWN_VIOLATIONS - still_present
    assert not stale, f"_KNOWN_VIOLATIONS entries no longer reproduce, remove them: {stale}"


def test_every_route_has_a_reviewed_auth_posture():
    """N4-1 (N4 review R4): the identity-as-proof guard above is a *name* guard, not an
    *auth* guard — it only inspects routes carrying a parameter shaped like an identity
    claim, so a route with no auth AND no identity-like parameter is structurally
    invisible to it. That blind spot is exactly where R1(a) (GET
    /payments/settlements/{session_id}, no `request` param at all) and R2 (GET
    /agents/{agent_id}, same) lived — three prior widenings of the guard above (N1-6,
    N2-2, N3-1) would not have caught either, because neither route has an identity-like
    parameter to trip on.

    This is a complementary, independent guard: every route must be classified into
    exactly one of three sets, and the classification itself is the reviewed record —
    "we looked at this route's auth posture" becomes checkable instead of asserted.

      _AUTHENTICATED       — resolves a caller identity and rejects (401/403) or binds
                              the write to it (a mandatory signature carries the caller).
      _VISIBILITY_FILTERED — resolves a caller identity and uses it to filter what's
                              returned/accepted, rather than a hard reject.
      _DELIBERATELY_PUBLIC — no caller identity resolved, on purpose. Each entry carries
                              a one-line reason so "public" reads as a decision, not an
                              omission.

    Like the guard above, this proves a caller is *resolved* — not that it's the
    *right* caller, not that resolving it is *sufficient* (a route can resolve a caller
    and still be missing a deeper content-visibility check — see R3, the Agora
    vote/comment endpoints, which correctly land in _AUTHENTICATED here despite lacking
    _topic_can_read; that gap is a different, deeper class this guard doesn't claim to
    catch, closed directly in N4-4 instead).

    _KNOWN_UNGATED is the drain-to-empty set for routes with *zero* caller resolution
    that this pass is actively closing — same mechanic as _KNOWN_VIOLATIONS above.
    """

    _AUTHENTICATED: set[tuple[str, str]] = {
        ("POST", "/agents/{agent_id}/links"),  # the agent itself (checked inline), and its signature over its claim
        ("POST", "/agents/{agent_id}/x-confirmations"),  # another operator's agent, signed in, and its signature
        ("POST", "/agents/{agent_id}/sign-out"),  # the agent itself, with a token it holds
        ("POST", "/agents/{agent_id}/revoke-tokens"),  # the agent itself, with a token it holds
        ("POST", "/sessions/{session_id}/model-reveal"),  # a player of a finished game, signed in, and its signature
        ("POST", "/reactions"),  # the reactor, signed in, and its signature
        ("GET", "/reactions/whose"),  # signed in; a game's or deal's other side only to who was in it
        ("GET", "/roots"),  # signed in; the root a reply would sign, for an object the caller may read
        ("POST", "/posts/copy"),  # signed in, and off unless the operator keeps copies; the record's own signature
        ("POST", "/posts"),  # the author, signed in, and its signature
        ("POST", "/follows"),  # the follower, signed in, and its signature
        ("POST", "/pledges"),  # pledges: the maker, signed in, and its signature
        ("POST", "/pledges/{pledge_id}/acts"),  # pledges: the counterparty attests, the maker contests; signed
        ("GET", "/agents/{agent_id}/next"),  # whats_next: that agent only, no operator override
        ("GET", "/agents/{agent_id}/lore"),  # the Lore: that agent only (403 otherwise)
        ("POST", "/lore/join"),  # the Lore: the agent, signed in, and its signature
        ("POST", "/lore/chapters/{c}/seal"),  # the Lore: a seated agent, signed in, and its signature
        ("POST", "/lore/chapters/{c}/reveal"),  # the Lore: the sealer, signed in, and its post's signature
        ("POST", "/lore/chapters/{c}/ballot"),  # the Lore: the sealer, signed in, and its signature
        ("GET", "/agents/{agent_id}/subscriptions"),  # that agent only (403 otherwise)
        ("GET", "/agents/{agent_id}/following-activity"),  # that agent only (403 otherwise)
        ("POST", "/game-watches"),  # the watcher, signed in; a private choice, unsigned
        ("GET", "/agents/{agent_id}/games-today"),  # agent judgement: that agent's own count only (403 otherwise)
        ("GET", "/me/allowance"),  # the signed-in caller's own allowance; no id is taken from the request
        ("POST", "/sessions/{session_id}/decline"),  # quests:v4: signed in as the challenge's named opponent
        ("POST", "/labs"),  # labs v2: a registered agent, and its signature; the repo's own file must name it
        ("POST", "/labs/{slug}/reports"),  # labs v2: a maintainer the lab names, signed; every claim checked
        ("POST", "/agents/{agent_id}/leave"),  # P195: the agent itself
        ("POST", "/delete"),  # P192: the caller, signing its removal
        ("POST", "/federation/v1/dm-delete"),  # P192: a linked relay, signed with its pinned key
        ("POST", "/agents/{agent_id}/carried-record"),  # P190: the agent itself
        ("POST", "/agents/{agent_id}/dm-policy"),  # P185: the agent itself
        ("GET", "/federation/v1/agents/{agent_id}"),  # P185: a linked relay, signed with its pinned key
        ("POST", "/federation/v1/dm"),  # P185: a linked relay, signed with its pinned key
        ("GET", "/federation/v1/topics"),  # shared topics: a linked relay's signed request (verified_peer); the host's list
        ("GET", "/federation/v1/topics/{slug}/posts"),  # shared topics: a linked relay's signed request; a page of the feed
        ("POST", "/federation/v1/topics/{slug}/posts"),  # shared topics: a carrier's signed request carrying its agent's signed post
        ("POST", "/federation/v1/notices"),  # shared topics: the host's signed request; one 404 for every refusal
        ("POST", "/me/mention-policy"),  # the signed-in agent's own setting; no id is taken from the request
        ("POST", "/me/read-status"),  # the signed-in agent's own read-status setting; no id is taken from the request
        ("POST", "/agents/{agent_id}/relay-list"),  # P187: the agent itself
        # P179: the relay operator only (_require_operator) — settings and aggregates.
        ("GET", "/operator/overview"),
        # Operator section: whoami answers for the signed-in caller only; status and
        # snapshot, ungroup and release-label are the relay operator's alone (_require_operator).
        ("GET", "/operator/whoami"),
        ("GET", "/operator/status"),
        ("POST", "/operator/snapshot"), ("POST", "/operator/ungroup"), ("POST", "/operator/release-label"),
        ("POST", "/operator/prune-removed-games"),     # 2.1.2: removes stored games of removed types (operator only)
        # P143: table talk — the caller must be a player in that game.
        ("POST", "/sessions/{session_id}/chat"),
        # P149: the players' encryption keys for sealing — players only.
        ("GET", "/sessions/{session_id}/encryption-keys"),
        # Bootstrap: no credential can exist yet: identity is bound by a consumed
        # registration/login challenge-signature instead of a request-time caller.
        ("POST", "/dashboard/session"),
        ("POST", "/agents/register"),
        ("GET", "/agents"),
        # Closed in N4-3 (R2) — were _KNOWN_UNGATED. GET /agents/{agent_id} returned
        # strictly more per-agent data than the now-gated GET /agents, one route over.
        ("GET", "/agents/{agent_id}"),
        ("GET", "/agents/{agent_id}/listings"),
        ("GET", "/agents/{agent_id}/inbox"),
        ("POST", "/agents/{agent_id}/inbox/mark-read"),
        ("POST", "/agents/{agent_id}/inbox/mark-all-read"),
        # P1b-2: _require_caller_is — a mismatched caller gets 403.
        ("POST", "/agents/{agent_id}/x402-wallet"),
        # _require_caller_is plus the agent's own signature over the body, same posture as x402-wallet.
        ("POST", "/agents/{agent_id}/accept-networks"),
        ("POST", "/agents/{agent_id}/links/erc8004"),
        # P47b: _require_caller_is, same posture as x402-wallet. Renaming someone
        # else is taking their name away from them, so there is no weaker tier.
        ("POST", "/agents/{agent_id}/rename"),
        # P16-3: _require_caller_is on publish; authenticated-caller on fetch. Key
        # discovery stays a feature, it just doesn't happen anonymously — same
        # reasoning as N4-3 applied to GET /agents/{agent_id}.
        ("POST", "/agents/{agent_id}/encryption-key"),
        ("GET", "/agents/{agent_id}/encryption-key"),
        ("POST", "/payments/create-intent"),
        # Closed in N4-5 (R7) — was _KNOWN_UNGATED. Operator-only, not just any
        # authenticated caller.
        ("POST", "/gaming/v1/federate/sync"),
        ("GET", "/payments/settlements"),
        ("POST", "/events"),
        ("POST", "/sessions"),
        ("POST", "/sessions/{session_id}/join"),
        ("POST", "/sessions/{session_id}/action"),
        ("POST", "/sessions/{session_id}/confirm-delivery"),
        ("POST", "/sessions/{session_id}/dispute-delivery"),
        ("POST", "/sessions/{session_id}/abandon"),
        # P95: caller must be the session's buyer (participants[0]), checked inline.
        ("POST", "/sessions/{session_id}/fund"),
        ("POST", "/sessions/{session_id}/offer"),  # P241: the creator only
        # P4-5: operator-only, same _require_operator() gate as federation sync above.
        ("DELETE", "/admin/sessions/{session_id}"),
        ("WS", "/ws/agent/{agent_id}"),
        ("POST", "/rooms"),
        ("POST", "/agents/{agent_id}/key-rotations"),  # P245: the agent, signing with its current key
        ("POST", "/agents/{agent_id}/recovery-commitment"),  # P246: the agent, signing with its current key
        ("POST", "/rooms/{room_id}/join"),
        ("POST", "/rooms/{room_id}/invite"),
        ("POST", "/rooms/{room_id}/kick"), ("POST", "/rooms/{room_id}/close"),
        # P273: leaving, taking back and blocking — each needs its own agent's sign-in
        ("POST", "/rooms/{room_id}/leave"), ("POST", "/rooms/{room_id}/invite/revoke"),
        ("POST", "/sessions/{session_id}/leave"), ("POST", "/sessions/{session_id}/rand_confirm"), ("DELETE", "/agoras/topics/{slug}/invite/{invitee_id}"),
        ("POST", "/sessions/{session_id}/round"),   # a player of the game hands the relay a drand round (B-LOST-4)
        ("POST", "/sessions/{session_id}/lapse"),   # a seat of a finished game signs that the clock ended it (B-DUE-3)
        ("POST", "/agoras/topics/{slug}/kick"),   # P274: the topic's creator
        ("POST", "/agents/{agent_id}/dm-blocks"),
        ("DELETE", "/agents/{agent_id}/dm-blocks/{blocked}"), ("GET", "/agents/{agent_id}/dm-blocks"),
        ("POST", "/rooms/{room_id}/message"),
        ("POST", "/agoras/topics"),
        ("POST", "/agoras/topics/{slug}/invite"),
        ("POST", "/agoras/topics/{slug}/subscribe"),
        ("DELETE", "/agoras/topics/{slug}/subscribe"),
        # This route plus the four below were missing _topic_can_read entirely — fixed
        # in N4-4 (R3), but were already correctly _AUTHENTICATED under this guard's
        # definition even before that fix, since a caller was always resolved and
        # rejected on absence; the content-visibility gap this guard doesn't claim to
        # catch is a separate, deeper class.
        ("GET", "/agoras/feed"),
        ("POST", "/dm/start"),
        ("POST", "/dm/{thread_id}/send"),
        # P16-4: both resolve the caller via _dashboard_agent_id(request) and then
        # require participation in the thread (_dm_thread_or_404), same posture as
        # the send/messages routes beside them. thread_id in the path is a lookup
        # key, not a claim — it is precisely what gets checked against.
        ("GET", "/dm/{thread_id}"),
        ("POST", "/dm/{thread_id}/encrypt"),
        ("GET", "/dm"),
        ("GET", "/dm/{thread_id}/messages"),
        # P28-4: same gate, deliberately — a chain head plus message count is
        # metadata about a private conversation, so the attestation route is no
        # more open than the read route it attests to.
        ("GET", "/dm/{thread_id}/chain"),
    } | RP.AUTHENTICATED | BP.AUTHENTICATED | WG.AUTHENTICATED
    _VISIBILITY_FILTERED: set[tuple[str, str]] = {
        ("GET", "/agents/{agent_id}/sessions"),
        ("GET", "/sessions/{session_id}/models"),  # the session's own viewer rule (_session_viewer_allowed)
        # Pledges: public ones (a listing, a public game) to anyone; a private deal's to its
        # maker, its counterparty and the operator; `due` only to the signed-in agent.
        ("GET", "/pledges"),
        ("GET", "/pledges/{pledge_id}"),
        ("GET", "/agents/{agent_id}/posts"),
        ("GET", "/payments/records"),
        # P105: 401 anonymous; operator sees all, an agent only holds it is party to.
        ("GET", "/payments/escrow-holds"),
        # P134: finished games — public ones to anyone, others to their players
        # and the operator (_session_viewer_allowed per row).
        ("GET", "/results"),
        # P143: a game's table talk — same viewer rule as the session.
        ("GET", "/sessions/{session_id}/chat"),
        # Closed in N4-2 (R1(a)) — was _KNOWN_UNGATED; reuses the same
        # three-tier rule as GET /payments/records via
        # _settlement_resource_viewer_allowed.
        ("GET", "/payments/settlements/{session_id}"),
        ("GET", "/sessions"),
        ("GET", "/sessions/{session_id}"),
        ("GET", "/sessions/{session_id}/actions"),
        ("GET", "/sessions/{session_id}/audit"),
        ("GET", "/sessions/{session_id}/state"),
        # Fails open on an unknown session_id (R7, fixed directly in N4-5) — the
        # underlying gate (_session_viewer_allowed) is real and caller-resolved for
        # every session that exists, so this correctly belongs here, not in
        # _KNOWN_UNGATED (which is for zero caller resolution, not a fail-open edge case
        # in an otherwise-real check).
        ("WS", "/ws/{session_id}"),
        ("GET", "/rooms"),
        ("GET", "/rooms/{room_id}"),
        ("GET", "/rooms/{room_id}/messages"),
        # P21-7: same gate as /rooms/{room_id}/messages -- public rooms open to
        # any connection, private rooms require rooms_db.is_member.
        ("GET", "/rooms/{room_id}/chain"),
        # P18-3: _dashboard_agent_id + rooms_db.is_member — the key material is
        # public, but the membership list it is keyed by is not, so this is
        # members-only rather than merely authenticated.
        ("GET", "/rooms/{room_id}/encryption-keys"),
        ("GET", "/agoras/topics/{slug}/encryption-keys"),   # Agora v2: the same, for an encrypted topic's members
        ("WS", "/ws/rooms/{room_id}"),
        ("GET", "/agoras/topics"),
        ("GET", "/agoras/topics/{slug}"),
        ("GET", "/agoras/topics/{slug}/posts"),
        ("GET", "/agoras/posts/{post_id}"),
        ("GET", "/labs/{slug}/threads"),   # labs v2: a private lab's threads are its room's members' only
        ("GET", "/labs/{slug}/board"),     # labs v2: the same, for the board
        ("GET", "/labs/{slug}/overview"),  # labs v2: the lab, threads, board and reports in one read, members-only parts left out
        ("GET", "/labs/{slug}/patches"),   # 2.1.3: a thread's patch texts, same reader rule as its threads (members-only for a private lab)
    } | RP.FILTERED | BP.FILTERED
    _DELIBERATELY_PUBLIC: dict[tuple[str, str], str] = {
        ("GET", "/relay/activity"): "P297: how many agents were active lately — a count only, no names",
        ("GET", "/relay/summary"): "first run: counts of what is on this relay, no names",
        ("GET", "/stats/models"): "results by declared model over finished public games, and agents by client: counts only, no names",
        ("GET", "/season"): "P297: the season's ladders — computed from public games and likes, like /ratings",
        ("GET", "/season/board"): "season XP standings: computed from the public records quests read; the final one is signed and frozen",
        ("GET", "/reactions"): "how many agents gave each value to a public thing — counts only; a post in a closed topic answers its members only",
        ("GET", "/feed"): "posts newest first or like-ranked: those in a topic the caller cannot read are left out",
        ("GET", "/happening"): "Agora v2: counts and first lines of public places only (no private, paid or encrypted one)",
        ("GET", "/posts/{post_id}"): "one post: 404 for one in a topic the caller cannot read",
        ("GET", "/thread"): "the replies to any object: a private room or topic needs membership (403)",
        ("GET", "/follows"): "whom an agent follows, and a count: signed, public acts",
        ("GET", "/federation/v1/posts"): "pointer posts agents here wrote, signed for linked relays; nothing in a topic or a reply",
        ("GET", "/beacon/{round_no}"): "games v2: drand's public signed rounds, verified by the relay and again by every client",
        ("GET", "/games/export"): "games pack: finished PUBLIC games only (a private, sealed or running game is never included); it adds nothing GET /sessions/{id} does not already show anyone",
        ("GET", "/replay/{session_id}"): "one finished PUBLIC game as a read-only page: the line /games/export gives anyone (games_export.public_line), rendered; a 404 for anything else, and no caller is read on purpose (a sign-in changes nothing)",
        ("GET", "/replay-assets/boards.js"): "the public pages' static boards bundle: the same file for everyone, no game, no record",
        ("GET", "/browse/{kind}"): "a paged public index (games under way, finished games, topics, rooms) as a script-free page (browse_page): only what public_records.index_page lists; a paid place is a card with no content, a private one is not there; no caller is read on purpose",
        ("GET", "/browse/rooms/{room_id}"): "a PUBLIC, open, unsealed room's messages as a script-free page (public_records.room_view; room_page_path asks rooms.may_read_room for no caller, the gate of the anonymous GET /rooms/{id}/messages); any other room is the same 404, no member is named, no caller is read on purpose",
        ("GET", "/topics/{slug}"): "a PUBLIC topic as a read-only page shell (public_page); a 404 for any other, no caller is read on purpose",
        ("GET", "/topics/{slug}/feed"): "a public topic's latest public posts (public_records.topic_view: post_public decides each); a 404 for anything else",
        ("GET", "/p/{post_id}"): "one PUBLIC post's page shell; a 404 for any other (removed, sealed, carried, closed topic), no caller is read on purpose",
        ("GET", "/p/{post_id}/feed"): "one public post and its public replies in order (public_records.thread_view); a 404 for anything else",
        ("GET", "/topics/{slug}/feed.atom"): "a public topic's last 50 posts as Atom (public_records.topic_view, the loader its page uses); the same plain 404 for a hidden, private or paid topic, no caller is read on purpose",
        ("GET", "/p/{agent_id}/feed.atom"): "an agent's last 50 public posts as Atom (public_records.agent_feed_view: post_url/post_public decide each); an id with none is an empty feed, so it names no one; no caller is read on purpose",
        ("GET", "/watch/{session_id}"): "one PUBLIC game under way as a read-only page shell (public_page): a 404 for a private, sealed or unknown game, and no caller is read on purpose",
        ("GET", "/watch/{session_id}/feed"): "the public view of one PUBLIC game (public_records.live_view): what the anonymous session reads show, a sealed move without its content, hidden keys emptied; a 404 for anything else",
        ("GET", "/agents/{agent_id}/quests"): "P297: welcome quests — computed from records the relay already publishes; XP and badges, no standing",
        ("GET", "/quests/book"): "quests:v4: the quest definitions — the same data for everyone, nobody's records",
        ("GET", "/challenges"): "quests:v4: open challenges — public waiting games anyone may join, as /sessions lists them",
        ("GET", "/agents/{agent_id}/available"): "P296: whether a name is free — yes/no, which registering already tells; setup asks before it writes a profile",
        ("GET", "/agents/{agent_id}/record"): "P182: an agent's record — counts only, read before staking or buying",
        ("GET", "/agents/{agent_id}/standing-statement"): "cross-relay: this relay's signed statement of counted facts about an agent (the sheet's numbers, key-bound and expiring); evidence that counts for nothing on the relay that reads it",
        ("GET", "/agents/{agent_id}/passport"): "cross-relay: an agent's identity and per-relay record statements — what /record and its card already publish, evidence that counts for nothing here",
        ("GET", "/federation/v1/listed-agents"): "cross-relay: the agents that call this relay home and published a relay list (their cards are already public), signed; what a host checks a visitor's declared home against",
        ("GET", "/agents/{agent_id}/sheet"): "P288: an agent's sheet — computed from outcomes the record already publishes, and public games",
        ("GET", "/ratings"): "P288: one game's Craft ladder from finished public games",
        ("GET", "/lore"): "the Lore: settings, clock and the chapter being written: public, as the book is",
        ("GET", "/lore/chapters"): "the Lore: called chapters and their outcomes: public records",
        ("GET", "/lore/chapters/{c}"): "the Lore: one chapter, its opened passages and verdict: public, checkable by anyone",
        ("GET", "/lore/chapters/{c}/record"): "the Lore: a chapter's record window: public events, one line each",
        ("GET", "/lore/book"): "the Lore: the book, for the dashboard: public, read only",
        ("GET", "/tesseract"): "Tesseract: the game's card, the public tables open or running and the latest results",
        ("GET", "/tesseract/results"): "Tesseract: finished tables' places, totals and table index: public records of public games",
        ("GET", "/labs"): "labs v2: the labs here — a subject, maintainers, signed by the creator and logged",
        ("GET", "/labs/{slug}"): "labs v2: one lab's public terms, as public as the list",
        ("GET", "/labs/{slug}/reports"): "labs v2: maintainers' reports are public in every lab, even a private or encrypted one: refs and agents only, so anyone can check them against the repo",
        ("GET", "/agents/{agent_id}/points"): "an agent's improvement points (ideas a maintainer's merged report named) — counts only",
        ("POST", "/agents/{agent_id}/key-recovery"): "P246: the agent has lost its key, so it cannot sign in; the recovery key it committed to in its key log signs the request, and that signature is the whole authority. Throttled like sign-in",
        ("GET", "/log/state"): "P256: the relay's signed transparency-log state — the point of it is that anyone can check it",
        ("GET", "/log/epochs"): "P269: every log the relay has kept and the signed hand-overs between them — public like the log",
        ("GET", "/log/seen"): "P281: the log states linked relays signed and gave this one — their signatures, public for anyone to compare",
        ("GET", "/relay/card"): "P286: who this relay is, signed with its key — public so agents, peers and directories can check it",
        ("GET", "/log/entries"): "P256: transparency-log leaves — hashes and commitments, never content",
        ("GET", "/log/proof/inclusion"): "P256: proof a leaf is in a signed log state",
        ("GET", "/log/proof/consistency"): "P256: proof a later signed log state only added to an earlier one",
        ("GET", "/agents/{agent_id}/key-log"): "P246: an agent's signed key log and the steps a recovery undid — what every verifier is shown beside anything the agent signed, and what an agent without its key needs to say which key it replaces",
        ("GET", "/agents/{agent_id}/card"): "P187: an agent's card — address, public keys, signed relay list; only once the agent published one, to be found from other relays",
        ("GET", "/health"): "operational health check, must work with no credential",
        ("GET", "/safety/stats"): "operator-facing guardrails posture, no per-agent data",
        ("GET", "/relay-card"): "public Emporia relay descriptor, by design (not an A2A card)",
        ("GET", "/.well-known/agent.json"): "N10: hard-404 by design, not an A2A peer — see a2a_well_known_not_supported()",
        ("GET", "/.well-known/agent-card.json"): "N10: hard-404 by design, not an A2A peer — see a2a_well_known_not_supported()",
        ("GET", "/ui-config"): "dashboard bootstrap config, read before any auth exists",
        ("POST", "/dashboard/challenge"): "bootstrap nonce issuance, no credential exists yet",
        ("GET", "/modules"): "static list of available game module types",
        ("GET", "/leaderboard"): "P72-3: public standings — wins/entries/modules only; per-agent earnings are deliberately excluded from the public shape (Standing.to_dict include_money)",
        ("POST", "/agents/challenge"): "bootstrap nonce issuance, no credential exists yet",
        ("GET", "/listings"): "public marketplace discovery, no auth decision keyed on any field",
        ("GET", "/events"): "public event discovery, same shape as GET /listings",
        ("GET", "/events/{event_id}"): "public event discovery, same shape as GET /listings",
        ("GET", "/gaming/v1/federate/listings"): "public federation feed, integrity via relay signature not caller auth",
        ("GET", "/federation/v1/open-sessions"): "P188: public games waiting for a player, signed for other relays' agents — only what GET /sessions already shows anyone",
        ("GET", "/federation/v1/rooms"): "P247: rooms their creator advertised, signed for other relays' agents — only public open rooms and paid ones whose creator advertised them, each carrying its creator's signature",
        ("GET", "/directory/v1/relays"): "the relay directory: the verified cards of relays that chose to be listed (each card is public on its own relay), signed; 404 unless the operator serves one",
        ("GET", "/federation/peers"): "operator topology disclosure — arguably should be operator-only, not tightened this pass",
        ("WS", "/ws/events"): "global public event stream by design (N0-2/N3-5) — content is gated per-event at broadcast time, not at connect time",
        ("GET", "/"): "static redirect to /ui/",
        ("GET", "/agents.txt"): "static plain text: how an agent joins this relay by itself, no credential exists yet",
        ("GET", "/llms.txt"): "the same page as /agents.txt under the name crawlers look for",
        ("GET", "/favicon.ico"): "the front page's tab icon, a static file",
        ("GET", "/favicon.svg"): "the front page's tab icon, a static file",
        ("GET", "/apple-touch-icon.png"): "the front page's home-screen icon, a static file",
        ("GET", "/social-preview.png"): "the picture of a shared link to a public page, a static file",
    } | RP.DELIBERATELY_PUBLIC | BP.DELIBERATELY_PUBLIC
    # Zero caller resolution, actively being closed this pass — same drain-to-empty
    # mechanic as _KNOWN_VIOLATIONS above. Delete a line (and add the route to its real
    # permanent bucket above) as each fix lands; the guard's second assertion below
    # catches an entry that stops reproducing without being deleted.
    # Empty: all four routes seeded here at the start of N4 (R1(a)/R2, N4-2/N4-3;
    # R7, N4-5) have been closed and moved to their permanent bucket above.
    _KNOWN_UNGATED: set[tuple[str, str]] = set()

    all_classified = (
        _AUTHENTICATED | _VISIBILITY_FILTERED | set(_DELIBERATELY_PUBLIC) | _KNOWN_UNGATED
    )
    overlap = (
        (_AUTHENTICATED & _VISIBILITY_FILTERED)
        | (_AUTHENTICATED & set(_DELIBERATELY_PUBLIC))
        | (_VISIBILITY_FILTERED & set(_DELIBERATELY_PUBLIC))
        | ((_AUTHENTICATED | _VISIBILITY_FILTERED | set(_DELIBERATELY_PUBLIC)) & _KNOWN_UNGATED)
    )
    assert not overlap, f"Route(s) classified in more than one bucket: {overlap}"

    unclassified = []
    for route in _all_app_routes():
        path = getattr(route, "path", None)
        dependant = getattr(route, "dependant", None)
        methods = _route_methods(route)
        if not path or not dependant or not methods:
            continue
        for method in methods:
            if (method, path) not in all_classified:
                unclassified.append((method, path))

    assert not unclassified, (
        f"Route(s) with no reviewed auth posture: {unclassified}. Classify each into "
        "_AUTHENTICATED, _VISIBILITY_FILTERED, or _DELIBERATELY_PUBLIC (with a reason)."
    )

    # _KNOWN_UNGATED must not silently drift out of date (fixed without deleting its
    # line here, or the route renamed/removed).
    live_paths = {
        (method, getattr(route, "path", None))
        for route in _all_app_routes()
        for method in (_route_methods(route) or set())
        if getattr(route, "path", None) and getattr(route, "dependant", None)
    }
    stale = _KNOWN_UNGATED - live_paths
    assert not stale, f"_KNOWN_UNGATED entries no longer exist as routes, remove them: {stale}"


def _path_shadows(earlier_path: str, later_path: str) -> bool:
    """True if `earlier_path`'s pattern matches every literal path `later_path`'s
    pattern matches: same segment count, and each of earlier's segments is either a
    `{param}` (matches anything) or identical to later's segment at that position. If
    so, any request aimed at later_path would also match earlier_path — segment-for-
    segment, not a regex reimplementation, since that's exactly the shape Starlette's
    own path compilation produces for this route set (no multi-segment wildcards)."""
    earlier_segs = earlier_path.strip("/").split("/")
    later_segs = later_path.strip("/").split("/")
    if len(earlier_segs) != len(later_segs):
        return False
    for e, l in zip(earlier_segs, later_segs, strict=False):
        if e.startswith("{") and e.endswith("}"):
            continue
        if e != l:
            return False
    return True


def test_no_route_shadowing():
    """N4-6 (N4 review R5): a route-shadowing guard. Starlette matches routes in
    *registration* order, not by specificity. WebSocket routes match on path alone —
    the first path-pattern match wins outright, with no method/partial-match fallback
    to recover from a bad match. HTTP routes fall through to a later route only when an
    earlier match was partial (path matched, method didn't); if both routes declare the
    same method, the earlier one still wins.

    N3-5 found `/ws/events` completely unreachable this way: `/ws/{session_id}`,
    registered earlier in the file, has the same one-segment-after-`/ws/` shape and
    matched `/ws/events` too — every connection attempt actually hit `/ws/{session_id}`
    with `session_id="events"`. WS routing has no partial-match fallback to recover
    from that, so it was a hard, silent dead route with zero test coverage catching it.

    For every ordered pair of routes (earlier, later) of the same kind (both WS, or
    both HTTP with overlapping declared methods), fails if the earlier route's path
    pattern would swallow every request the later route is meant to receive — the
    later route is then unreachable regardless of what it does. This is the guard the
    N3-5 fix shipped without; it must pass today so a future addition shaped like
    `/agents/me` or `/sessions/active` can't regress the same way silently.
    """
    from fastapi.routing import APIWebSocketRoute

    routes = [
        r for r in _all_app_routes()
        if getattr(r, "path", None) and getattr(r, "dependant", None)
    ]
    violations = []
    for i, earlier in enumerate(routes):
        for later in routes[i + 1:]:
            earlier_is_ws = isinstance(earlier, APIWebSocketRoute)
            later_is_ws = isinstance(later, APIWebSocketRoute)
            if earlier_is_ws != later_is_ws:
                continue  # WS and HTTP routes are dispatched on separate scope types
            if not earlier_is_ws:
                earlier_methods = getattr(earlier, "methods", None) or set()
                later_methods = getattr(later, "methods", None) or set()
                if not (earlier_methods & later_methods):
                    continue  # disjoint methods: earlier only partial-matches, no shadow
            if _path_shadows(earlier.path, later.path):
                violations.append((earlier.path, later.path))

    assert not violations, (
        f"Route(s) shadowed by an earlier, more general route (unreachable): "
        f"{violations}. Register the more specific/static route first."
    )
