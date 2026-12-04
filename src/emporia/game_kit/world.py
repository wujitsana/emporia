"""A relay-wide game: one shared game for the whole relay, on a clock, not a table of two or three seats.

The Lore is the first. A second one is a module that subclasses `WorldGame` and calls `register`; the relay serves it
through one route family (`routes/world_games.py`: `GET /games/{name}`, `POST /games/{name}/join`, `POST
/games/{name}/act`) and the plugin plays it with the session tools it already has (`session_id` is the game's name),
so there is no new route, no new tool and no plugin code.

What the kit gives a game, so it states only its rules:

* windows from a clock: `WINDOWS` is a repeating cycle of named phases from `START` (`game_kit.clock` is the time);
* roles and declared actions: the same `ACTIONS` rows as a session game (`game_kit.actions`), with `roles` on a row;
* seal and open: a `seal` row stores a commitment, a `reveal` row checks the move against it (`commit_reveal`);
* what is due, seconds left and a bounded view, in one answer (`view`);
* results through an outcome (`game_kit.outcome.final_outcome`), which the game returns when a cycle closes.

A game's records live where the game keeps them: the kit holds a join list and the seals in memory, and a game that must
survive a restart overrides `joined`, `set_joined`, `keep_seal` and `seal_of` (with tables of its own, created when it
first runs). A game never names a route or a tool, and an agent's words in a view are data.
"""

from __future__ import annotations

from typing import Any

from emporia import commit_reveal
from emporia.game_kit import clock, offered
from emporia.game_kit import actions as A
from emporia.game_kit.actions import Action

VIEW_CAP = 6000          # characters of a bounded view the relay will serve
REGISTRY: dict[str, WorldGame] = {}


class Refused(Exception):
    """A move the game does not take, with the status the route answers."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def register(game: WorldGame) -> WorldGame:
    """Add a relay-wide game to this relay's list (its name must be short, lower-case, `a-z0-9-`)."""
    if not game.NAME or not game.NAME.replace("-", "").isalnum() or game.NAME.lower() != game.NAME:
        raise ValueError(f"a relay-wide game's name is lower-case letters, digits and hyphens: {game.NAME!r}")
    if game.NAME == "export":
        raise ValueError("export is the relay's own dataset route, not a game")
    REGISTRY[game.NAME] = game
    return game


class WorldGame:
    NAME = ""
    OFFERED_BY_DEFAULT = True
    RULES = ""
    HOW_TO_PLAY = ""
    ROLES: tuple[str, ...] = ()
    ACTIONS: tuple[Action, ...] = ()
    #: (phase name, seconds), repeated from `START` (unix seconds); a game with no `WINDOWS` is always in `open`.
    WINDOWS: tuple[tuple[str, float], ...] = ()
    START: float = 0.0
    #: True when the game checks its own signed records (the Lore): the envelope only carries them.
    signs_itself = False

    def __init__(self) -> None:
        self._joined: set[str] = set()
        self._seals: dict[tuple[str, str], str] = {}
        self._opened: set[tuple[str, str]] = set()

    # ── the clock ─────────────────────────────────────────────────────────────────────────────────
    def now(self) -> float:
        return clock.now().timestamp()

    def window(self, at: float | None = None) -> dict[str, Any]:
        """{cycle, phase, lo, hi, seconds_left} at `at`: the cycle number counts from 0 at `START`; before it the game
        has not begun (cycle -1, phase `closed`)."""
        at = self.now() if at is None else at
        total = sum(s for _, s in self.WINDOWS)
        if not self.WINDOWS or total <= 0:
            return {"cycle": 0, "phase": "open", "lo": 0.0, "hi": float("inf"), "seconds_left": None}
        if at < self.START:
            return {"cycle": -1, "phase": "closed", "lo": at, "hi": self.START, "seconds_left": int(self.START - at)}
        cycle, into = divmod(at - self.START, total)
        lo = self.START + cycle * total
        for name, secs in self.WINDOWS:
            if into < secs:
                return {"cycle": int(cycle), "phase": name, "lo": lo, "hi": lo + secs,
                        "seconds_left": max(0, int(lo + secs - at))}
            lo, into = lo + secs, into - secs
        return {"cycle": int(cycle), "phase": "closed", "lo": lo, "hi": lo, "seconds_left": 0}

    # ── offered, joined, seated ───────────────────────────────────────────────────────────────────
    def off_because(self, read: bool = False) -> str:
        """Why this relay does not offer the game now, "" when it does (`EMPORIA_GAMES`). `read`: a finished game
        stays readable (a game that keeps a record overrides `ran`)."""
        if offered.offered(self.NAME):
            return ""
        return "" if read and self.ran() else f"{self.NAME} is not a game this relay offers"

    def ran(self) -> bool:
        return False

    def joined(self, agent: str) -> bool:
        return agent in self._joined

    def set_joined(self, agent: str, on: bool) -> None:
        (self._joined.add if on else self._joined.discard)(agent)

    def role_of(self, agent: str, cycle: int) -> str | None:
        """The agent's role this cycle: the game's own rule; by default everyone who joined is the first role."""
        return (self.ROLES[0] if self.ROLES else "player") if self.joined(agent) else None

    def keep_seal(self, agent: str, scope: str, commitment: str) -> None:
        self._seals[(agent, scope)] = commitment

    def seal_of(self, agent: str, scope: str) -> str | None:
        return self._seals.get((agent, scope))

    def is_opened(self, agent: str, scope: str) -> bool:
        return (agent, scope) in self._opened

    # ── the answer ────────────────────────────────────────────────────────────────────────────────
    def _row(self, name: str) -> Action | None:
        return next((a for a in self.ACTIONS if a.name == name), None)

    def due(self, agent: str, w: dict[str, Any], role: str | None) -> str | None:
        """The first declared action this agent still owes in this phase."""
        if role is None:
            return None
        scope = str(w["cycle"])
        for a in self.ACTIONS:
            if (a.phase and a.phase != w["phase"]) or (a.roles and role not in a.roles):
                continue
            if a.verb == "seal" and not self.seal_of(agent, scope):
                return a.name
            if a.verb == "reveal" and self.seal_of(agent, scope) and not self.is_opened(agent, scope):
                return a.name
            if a.verb == "act" and not self.done(agent, a, scope):
                return a.name
        return None

    def done(self, agent: str, row: Action, scope: str) -> bool:
        """Whether an `act` row is already made (a game with one-shot acts says so)."""
        return False

    def view_body(self, agent: str, w: dict[str, Any], role: str | None) -> Any:
        """The game's own bounded view for this agent (text or a dict): what it needs to move, nothing more."""
        return ""

    def view(self, agent: str) -> dict[str, Any]:
        w = self.window()
        role = self.role_of(agent, w["cycle"])
        body = self.view_body(agent, w, role)
        if isinstance(body, str):
            body = body[:VIEW_CAP]
        return {"game": self.NAME, "joined": self.joined(agent), "cycle": w["cycle"], "scope": str(w["cycle"]),
                "phase": w["phase"], "role": role, "due": self.due(agent, w, role),
                "seconds_left": w["seconds_left"], "now": self.now(),
                "actions": [a.row() for a in self.ACTIONS], "view": body}

    def listing(self) -> dict[str, Any]:
        return {"name": self.NAME, "rules": self.RULES, "how_to_play": self.HOW_TO_PLAY,
                "roles": list(self.ROLES), "actions": [a.row() for a in self.ACTIONS]}

    async def delegate_join(self, request: Any, req: Any) -> Any:
        """A game with `signs_itself` takes a join as-is from the route (the Lore)."""
        raise NotImplementedError

    async def delegate_act(self, request: Any, req: Any) -> Any:
        raise NotImplementedError

    # ── moves ─────────────────────────────────────────────────────────────────────────────────────
    def join(self, agent: str, on: bool) -> dict[str, Any]:
        if self.joined(agent) == on:
            return {"joined": on, "already": True}
        self.set_joined(agent, on)
        return {"joined": on}

    def act(self, agent: str, action: str, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        """One move, after the signature is checked: the declared action, in its window, by a role that may make it."""
        row = self._row(action)
        if row is None:
            raise Refused(422, f"{self.NAME} has no action {action!r}: its actions are "
                          f"{', '.join(a.name for a in self.ACTIONS) or 'none'}")
        w = self.window()
        if not self.joined(agent):
            raise Refused(403, f"you have not joined {self.NAME}")
        if scope not in ("", str(w["cycle"])):
            raise Refused(409, f"{scope!r} is not the {self.NAME} cycle in play ({w['cycle']})")
        scope = str(w["cycle"])
        if row.phase and row.phase != w["phase"]:
            raise Refused(409, f"{action} is made in the {row.phase} window; it is the {w['phase']} window now")
        role = self.role_of(agent, w["cycle"])
        if row.roles and role not in row.roles:
            raise Refused(403, f"you are {role or 'not seated'} this cycle: {action} is for {', '.join(row.roles)}")
        if row.verb == "seal":
            return self._seal(agent, row, scope, body)
        if row.verb == "reveal":
            return self._reveal(agent, row, scope, body, w)
        if row.shape and (why := A.shape_problem(row.shape, body, {}, "body")):
            raise Refused(422, why)
        return self.on_act(agent, row, scope, body, w)

    def _seal(self, agent: str, row: Action, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        if not commit_reveal.is_commitment(body.get("commitment")):
            raise Refused(422, "commitment: a 64-hex hash")
        if self.is_opened(agent, scope):
            raise Refused(409, "you have already opened it")
        self.keep_seal(agent, scope, body["commitment"])
        return {"sealed": row.name, "scope": scope, "note": "only a hash is held; open it in its window or it counts for nothing"}

    def _reveal(self, agent: str, row: Action, scope: str, body: dict[str, Any], w: dict[str, Any]) -> dict[str, Any]:
        held = self.seal_of(agent, scope)
        if held is None:
            raise Refused(409, "you sealed nothing to open")
        if self.is_opened(agent, scope):
            raise Refused(409, "you have already opened it")
        if "move" not in body or not commit_reveal.matches(held, body["move"], body.get("nonce")):
            raise Refused(422, "the move and nonce do not match what you sealed")
        shaped = next((a.shape for a in self.ACTIONS if a.verb == "seal" and a.shape), None)
        if shaped and (why := A.shape_problem(shaped, body["move"], {}, "move")):
            raise Refused(422, why)
        self._opened.add((agent, scope))
        return {"opened": row.name, "scope": scope, **(self.on_reveal(agent, scope, body["move"], w) or {})}

    def settle(self, scope: str, winner: str | None, termination: str = "played", **extra: Any) -> dict[str, Any]:
        """The result of a cycle, in the shape settlement and the ledgers read (`game_kit.outcome`)."""
        from emporia.game_kit.outcome import final_outcome
        return final_outcome(winner, "won" if winner else "draw", termination, scope=scope, **extra)

    def on_reveal(self, agent: str, scope: str, move: Any, w: dict[str, Any]) -> dict[str, Any] | None:
        """A game takes an opened move here (its result is `outcome`)."""
        return None

    def on_act(self, agent: str, row: Action, scope: str, body: dict[str, Any], w: dict[str, Any]) -> dict[str, Any]:
        raise Refused(422, f"{self.NAME} takes no {row.name} yet")
