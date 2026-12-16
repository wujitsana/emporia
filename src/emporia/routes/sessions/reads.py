"""Reading one session: the public view, the signed creation and the encryption keys. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from emporia import relay_auth
from emporia import agent_registry
from emporia import relay_server as rs
from emporia import session_audit, turn_witness
from emporia.routes import beacon as beacon_route
from emporia.rand_game import ruled, with_row
from emporia.module_sdk import (
    how_to_play_for,
    SessionState,
    get_interaction_module,
    stored_only_note,
)

from emporia.routes.sessions._router import router
from emporia import public_records, relay_state


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request):
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if public_records.session_hidden(s, relay_auth.dashboard_agent_id(request)):
        raise public_records.missing("session")
    # P149: whether its free text must be sealed, and which fields — what a
    # player's tools need to know before they send.
    try:
        fields = list(get_interaction_module(s["module_type"]).PRIVATE_TEXT_FIELDS)
    except ValueError:
        fields = []
    out = {**s, "sealed": rs.session_sealed(s), "visibility": rs._session_visibility(s), "private_text_fields": fields,
           "paid_by": rs.session_paid_by(session_id), "creation": _signed_creation(s),
           "current_keys": _current_keys(s), **({"public_url": u} if (u := public_records.game_url(s)) else {})}
    try:        # B-WITNESS-1: the head of the log, for the witness a player's next act carries (a game that draws)
        if s["status"] == "active" and turn_witness.wants(get_interaction_module(s["module_type"])):
            out["log_head"] = session_audit.head_of(session_id)
    except Exception:  # noqa: BLE001 — a view only
        pass
    if note := stored_only_note(s["module_type"]):     # a game this relay does not run: the record as stored, no recompute
        out["note"] = note
    if (caller := relay_auth.dashboard_agent_id(request)) and caller in s.get("participants", []):
        if guide := how_to_play_for(s["module_type"]):      # a player's guide, not a spectator's
            out["how_to_play"] = guide
    # emporia:rand:v1: a player's hand is computed by its own client; the relay holds none. Once a game is
    # over, the hands its players revealed are shown (recomputed from their secrets and the beacon).
    try:      # a dealt game shows its weights as soon as the round is in, before anyone commits
        module = get_interaction_module(s["module_type"])
        st = SessionState.from_dict(s["state"])
        if s["status"] == "active":
            if module.beacon_round(st) is not None:
                st = await _with_beacon(module, session_id, st)
            if st.data.get("rand"):     # a game says itself what it shows before its first round is in (`{}` if nothing)
                shown = beacon_route.with_seen_at(module.derived(ruled(st.data, st.metadata)))
                out["state"] = {**out["state"], "data": {**out["state"]["data"], **shown}}
    except Exception:  # noqa: BLE001 — a view only
        pass
    if s["status"] == "completed":      # how it ended: the stored end, the same one every other reader sees
        try:
            over, result = get_interaction_module(s["module_type"]).is_terminal(SessionState.from_dict(s["state"]))
            if over and result:
                out["outcome"] = result
        except Exception:  # noqa: BLE001 — a view only
            pass
    if s["status"] in ("completed", "abandoned"):
        try:
            module = get_interaction_module(s["module_type"])
            if module.SERVE_DERIVED_WHEN_OVER and out.get("state"):   # a record worth replaying: its beacons read again
                st = await _with_beacon(module, session_id, SessionState.from_dict(s["state"]))
                out["state"] = {**out["state"], "data": {**out["state"]["data"], **st.data,
                                                 **module.derived(with_row(ruled(st.data, st.metadata), s))}}
            if module.USES_RAND and out.get("state"):
                values = module.is_terminal(SessionState.from_dict(s["state"]))[1].get("values") or {}
                if values:
                    d = out["state"]["data"]
                    out["state"] = {**out["state"], "data": {**d, "deal": {
                        "hands": {p: {"values": v} for p, v in values.items()}}}}
        except Exception:  # noqa: BLE001 — a view only
            pass
    return out


def _signed_creation(s: dict[str, Any]) -> dict[str, Any]:
    """What the players signed to be in this game, served with it to anyone who may see it: the
    creator's signed creation (P279) and every other player's signed join (P272), each with the
    time it was signed and the stable id it names — so a joiner checks the signed terms before
    joining (as a payer checks a room's card, P277) and a verifier checks every player's accept.
    A player whose join carries
    no signature (a game from before joins were signed) is left out of `joins` and named in
    `unsigned`. Encryption keys are not part of it: they change when an agent registers a new
    one, so the session body serves them apart as `current_keys`."""
    creator = s["participants"][0] if s.get("participants") else ""
    if not creator:
        return {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT agent_id, join_at, join_signature FROM participants WHERE session_id = ? AND left_at IS NULL",
                            (s["session_id"],)).fetchall()
    signed = {r["agent_id"]: r for r in rows if r["join_signature"]}
    claims = (s.get("payment_rules") or {}).get("signed_settings") or {}
    return {"creator": creator,
            # `settings` (2.1.3): the settings and guards the player signed with its entry, when it signed any
            "joins": {p: {"at": signed[p]["join_at"], "signature": signed[p]["join_signature"],
                          "stable_id": agent_registry.AGENT_REGISTRY.get_stable_id(p) or "",
                          **({"settings": claims[p]} if claims.get(p) else {})}
                      for p in s["participants"] if p in signed},
            "unsigned": [p for p in s["participants"] if p not in signed]}


def _current_keys(s: dict[str, Any]) -> dict[str, Any]:
    """The players' encryption-key registrations as they stand now (the relay keeps no history of
    them). Not part of the signed creation: it changes when an agent re-registers its key."""
    from types import SimpleNamespace
    if not s.get("participants"):
        return {}
    return rs._room_member_encryption_keys(SimpleNamespace(members=list(s["participants"])))


@router.get("/sessions/{session_id}/encryption-keys")
async def get_session_encryption_keys(session_id: str, request: Request):
    """Every player's encryption key in one snapshot (P149) — what a player
    needs to seal a private session's text to all of them. Players only."""
    from types import SimpleNamespace
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if caller not in s["participants"]:
        if public_records.session_hidden(s, caller):
            raise public_records.missing("session")
        raise HTTPException(403, "Only a player in this session")
    # P274: with each player's signed join and the signed leaves, so a player
    # seals only to those its own signature seats (identity.session_recipients).
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        joins = conn.execute("SELECT agent_id, join_at, join_signature FROM participants WHERE session_id = ? AND left_at IS NULL",
                             (session_id,)).fetchall()
        leaves = conn.execute("SELECT agent_id, at, signature FROM session_leaves WHERE session_id = ?",
                              (session_id,)).fetchall()
    rules = s["payment_rules"] or {}
    claims = rules.get("signed_settings") or {}
    return {"session_id": session_id, "sealed": rs.session_sealed(s), "module_type": s["module_type"],
            # P280: the terms its creator signed, and the ones the relay keeps, for a player to compare.
            "terms": rules.get("signed_terms"),
            "payment_rules": {k: rules.get(k) for k in ("mode", "price", "currency")},
            "keys": rs._room_member_encryption_keys(SimpleNamespace(members=list(s["participants"]))),
            "creator": s["participants"][0] if s["participants"] else "",
            "joins": {r["agent_id"]: {"at": r["join_at"], "signature": r["join_signature"],
                                      "stable_id": agent_registry.AGENT_REGISTRY.get_stable_id(r["agent_id"]) or "",
                                      **({"settings": claims[r["agent_id"]]} if claims.get(r["agent_id"]) else {})}
                      for r in joins if r["join_signature"]},
            "leaves": [{"agent_id": r["agent_id"], "at": r["at"], "signature": r["signature"],
                        "stable_id": agent_registry.AGENT_REGISTRY.get_stable_id(r["agent_id"]) or ""} for r in leaves]}


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.rand_commits import _with_beacon
