"""Relay-wide games, one route family: `GET /games`, `GET /games/{name}`, `POST /games/{name}/join` and
`POST /games/{name}/act`.

A game (`game_kit.world.WorldGame`, registered by name) answers all three, so a second relay-wide game is a relay module
and nothing else: no route, no plugin tool, no plugin code. The Lore is served through it too (`world_lore`), and its own
`/lore...` routes stay as they are for the 2.1.1 plugins that call them.

* `GET /games/{name}`: phase, the caller's role, what is due, seconds left and a bounded view, for the signed-in caller.
* `POST /games/{name}/join`: `{on, at, signature}`.
* `POST /games/{name}/act`: one signed envelope, `{action, scope, body, at, signature}`; `scope` names the cycle (a chapter,
  a round), `body` is the action's fields and only its hash is signed (`emporia:game-act:v1`).

Every route takes the agent from the signed-in caller, never from the path or the body. A game that is not offered
(`EMPORIA_GAMES`) answers 404 with the reason, as the Lore does. `/games/export` is a route of its own, included first;
a game cannot be named `export`.
"""

from __future__ import annotations

import hashlib
from emporia.canonical import canonical_strict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from emporia import relay_auth
from emporia import agent_registry
from emporia import relay_server as rs
from emporia import wire
from emporia.game_kit import world
from emporia.logging_config import mark_expected
from emporia.routes import world_lore
from emporia import relay_state
from emporia import agent_rows

router = APIRouter()
SIGNED_AT_FRESH_S = 600
world.register(world_lore.LoreGame())


class GameJoinIn(BaseModel):
    on: bool = True
    at: str = ""
    signature: str = ""


class GameActIn(BaseModel):
    action: str
    scope: str = ""
    body: dict[str, Any] = Field(default_factory=dict)
    at: str = ""
    signature: str = ""


def _game(name: str, read: bool = False, write: bool = False) -> world.WorldGame:
    game = world.REGISTRY.get(name) if name != "export" else None
    if game is None:
        mark_expected()
        raise HTTPException(404, f"this relay has no relay-wide game named {name!r}")
    if game.signs_itself and write:
        return game                           # its own functions ask where they mean to (a seal made before it went off still opens)
    if why := game.off_because(read):
        mark_expected()                       # a game this relay does not offer: clients probe, and the 404 is the answer
        raise HTTPException(404, why)
    return game


def _caller(request: Request, limit: bool) -> str:
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "sign in first")
    if limit:
        relay_auth.require_registered(caller)
        relay_auth.enforce_agent_rate_limit(caller)
    return caller


def _verify(game: world.WorldGame, caller: str, action: str, scope: str, body: dict[str, Any], at: str,
            signature: str) -> dict[str, Any]:
    """The envelope's signature, over the game, action, scope and the body's hash, within ten minutes of the clock;
    returns the signed payload."""
    when = wire.when_of(at) if at else None
    if when is None:
        raise HTTPException(400, "at must be an ISO 8601 time")
    if abs(game.now() - when.timestamp()) > SIGNED_AT_FRESH_S:
        raise HTTPException(400, "the request is too old or too far ahead: sign it again")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = agent_rows.stable_id_row(conn, caller)
    stable = str((row["stable_id"] if row else "") or "")
    signed = wire.signed_game_act_payload(rs.relay_id(), game.NAME, action, scope, body, stable, at)
    if not signature or not agent_registry.AGENT_REGISTRY.verify_signature(caller, signed, signature):
        raise HTTPException(403, "the signature does not verify against your key")
    return signed


_SEEN: dict[tuple[str, str, str], float] = {}


def _fresh_signature(game: world.WorldGame, caller: str, signed: dict[str, Any]) -> None:
    """A signed record already taken is refused (409): inside the freshness window a captured envelope would run again.
    Keyed by what was signed, never by the signature's text, which decodes the same under many spellings (padding,
    alphabet, stray characters). The relay remembers them for twice that window; a restart forgets them, and the
    freshness bounds a replay after it."""
    now = game.now()
    for key in [k for k, t in _SEEN.items() if now - t > 2 * SIGNED_AT_FRESH_S]:
        del _SEEN[key]
    key = (game.NAME, caller, hashlib.sha256(canonical_strict(signed).encode()).hexdigest())
    if key in _SEEN:
        raise HTTPException(409, "this signed record was already taken: sign it again")
    _SEEN[key] = now


def _run(call: Any, *args: Any) -> dict[str, Any]:
    try:
        return call(*args)
    except world.Refused as e:
        raise HTTPException(e.status, e.detail) from None


@router.get("/games")
async def list_games(request: Request) -> dict[str, Any]:
    """The relay-wide games this relay offers: name, rules, how to play, roles and declared actions (signed in)."""
    _caller(request, limit=False)
    return {"games": [g.listing() for g in world.REGISTRY.values() if not g.off_because()], "relay_id": rs.relay_id()}


@router.get("/games/{name}")
async def get_game(name: str, request: Request) -> dict[str, Any]:
    """Phase, the caller's role, what is due, seconds left and a bounded view."""
    game = _game(name, read=True)
    caller = _caller(request, limit=False)
    return {**game.view(caller), "relay_id": rs.relay_id()}


@router.post("/games/{name}/join")
async def join_game(name: str, request: Request, req: GameJoinIn):
    game = _game(name, write=True)
    if game.signs_itself:
        return await game.delegate_join(request, req)
    caller = _caller(request, limit=True)
    _fresh_signature(game, caller, _verify(game, caller, "join", "", {"on": req.on}, req.at, req.signature))
    return _run(game.join, caller, req.on, req.at, req.signature)


@router.post("/games/{name}/act")
async def act_game(name: str, request: Request, req: GameActIn):
    game = _game(name, write=True)
    if game.signs_itself:
        return await game.delegate_act(request, req)
    caller = _caller(request, limit=True)
    _fresh_signature(game, caller, _verify(game, caller, req.action, req.scope, req.body, req.at, req.signature))
    return _run(game.act, caller, req.action, req.scope, req.body, req.at, req.signature)
