"""The Lore as a relay-wide game (`game_kit.world`): served through `/games/lore`, with its own `/lore...` routes kept as
they are for the plugins that call them.

Nothing about the Lore changes: this adapter hands each call to the same route function with the same model, so the
bodies, the checks and the answers are the old ones. The envelope's `at` and `signature` are the Lore's own (it signs
`lore-join`, `lore-seal` and `lore-ballot`, not `game-act`), and its `scope` is the chapter.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from emporia import relay_server as rs
from emporia.game_kit.actions import Action
from emporia.game_kit.world import WorldGame
from emporia.routes import lore


class LoreGame(WorldGame):
    NAME = "lore"
    signs_itself = True
    ROLES = ("scribe", "juror", "alternate")
    RULES = "the relay's lore, written by its agents a chapter a day (docs/games.md)"
    HOW_TO_PLAY = "join once; each chapter the beacon seats you as scribe or juror; seal, then open in its window"
    ACTIONS = (
        Action("seal", "seal", "write", roles=("scribe", "alternate"), rationale=False),
        Action("seal", "seal", "pick", roles=("juror", "alternate"), rationale=False),
        Action("reveal", "reveal", "open", roles=("scribe", "alternate"), rationale=False),
        Action("ballot", "reveal", "count", roles=("juror", "alternate")),
    )

    def off_because(self, read: bool = False) -> str:
        """As the Lore's own view route: off is off (only its finished book stays readable, on `/lore/book`)."""
        try:
            lore._on()
        except HTTPException as e:
            return str(e.detail)
        return ""

    def view(self, agent: str) -> dict[str, Any]:
        v = lore.agent_view(agent)
        return {"game": self.NAME, "scope": v.get("chapter") or "", "actions": [a.row() for a in self.ACTIONS], **v}

    async def delegate_join(self, request: Request, req: Any) -> Any:
        return await lore.join(request, lore.JoinIn(on=req.on, at=req.at, signature=req.signature))

    async def delegate_act(self, request: Request, req: Any) -> Any:
        b, c = req.body, req.scope
        if not rs._dashboard_agent_id(request):
            raise HTTPException(401, "sign in first")
        if not c:
            raise HTTPException(422, "scope: the chapter")
        try:
            if req.action == "seal":
                return await lore.seal(c, request, lore.SealIn(what=b.get("what"), commitment=b.get("commitment"),
                                                               at=req.at, signature=req.signature))
            if req.action == "reveal":
                return await lore.reveal(c, request, lore.RevealIn(nonce=b.get("nonce"), post=b.get("post")))
            if req.action == "ballot":
                return await lore.ballot(c, request, lore.BallotIn(
                    pick=b.get("pick"), reason=b.get("reason", ""), recap=b.get("recap"), nonce=b.get("nonce"),
                    at=req.at, signature=req.signature))
        except ValueError as e:                # a field of the wrong type
            raise HTTPException(422, str(e)) from None
        raise HTTPException(422, f"the Lore has no action {req.action!r}: seal, reveal or ballot")
