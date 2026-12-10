"""A game declares its draws; the hooks the relay and the clients already ask are answered from that.

A game that draws from the public beacon (`emporia:rand:v1`) says which draws it takes, as data:

    class Gates(BeaconGame, InteractionModule):
        DRAWS = Draws(table=[Public("first"), Hidden("card")], turn=Turn("play"))

* `table`: draws from the table's round, the latest round its players' commitments name. `Public(name)` is a draw
  anybody computes from the round alone; `Hidden(name)` is one only its player computes until it reveals its secret.
* `turn`: a draw per turn. `Turn(action)` names the action whose payload names the round the next turn draws from.
* `creation`: public draws from a round the creator names in the config, with no commitments (dealt Blotto's field
  weights): `Public(name, round_key=..., when=...)`.

`BeaconGame` then gives the defaults of the module interface (`module_sdk.InteractionModule`): `USES_RAND`,
`beacon_round`, `with_beacon`, `creation_round`, `first_to_move`, `fill_move`, `turn_watch` and the served `draw` view;
and the refusals and the end every drawing game shares: `void_problem`, `not_dealt_problem`, `turn_round_problem`,
`lost_round_end`. The game writes its draw functions (what a round's signature gives: `rand_game.pick`, `rand.priv`)
and compares no round with a clock. Every hook stays overridable: this is the default, not a second interface.

Pure: stdlib, `emporia.rand`, `emporia.rand_game` and the module SDK's state type only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from emporia import rand, rand_game
from emporia.module_sdk import SessionState


@dataclass(frozen=True)
class Public:
    """A draw anybody computes from the round's signature alone. `at_end`: the relay uses it only to settle, so the
    round is read into the game once the play has ended (`data["ended"]`), not when the table fills. A creation
    draw also says where its round is: `round_key`, the config key that names it, and `when`, the config key that
    turns the draw on ("" when every game of the module takes it)."""
    name: str
    at_end: bool = False
    round_key: str = ""
    when: str = ""


@dataclass(frozen=True)
class Hidden:
    """A draw only its player computes (from the round and its own committed secret) until it reveals the secret.
    The relay needs the round only to settle."""
    name: str


@dataclass(frozen=True)
class Turn:
    """A draw per turn: `action` is the action whose payload names (`"round"`) the drand round the next turn draws
    from. `log` is the key of `state.data` that lists the turns made, each `{"n", "by", "round", ...}`; a game that
    keeps its turns another way (sealed sets) overrides `draw_rounds`, `fill_move` and `turn_watch`."""
    action: str
    log: str = "moves"


@dataclass(frozen=True)
class Draws:
    """What a game draws, as data. `words` replaces the few words of the shared refusals that name a game's own
    things (`rand_game.WORDS`)."""
    table: tuple[Public | Hidden, ...] = ()
    turn: Turn | None = None
    creation: tuple[Public, ...] = ()
    words: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "table", tuple(self.table))
        object.__setattr__(self, "creation", tuple(self.creation))
        object.__setattr__(self, "words", {**rand_game.WORDS, **self.words})
        if self.creation and (self.table or self.turn):
            raise ValueError("a game draws from a round named at its creation, or from its players' commitments: "
                             "not both (the state keeps one round's signature in rand.beacon_sig)")
        if any(not d.round_key for d in self.creation) or len({(d.round_key, d.when) for d in self.creation}) > 1:
            raise ValueError("creation draws come from one round: each names the same round_key (and when)")

    @property
    def commits(self) -> bool:
        """Whether the players commit a secret and a round with their create or join (`USES_RAND`)."""
        return bool(self.table or self.turn)

    @property
    def read_at_start(self) -> bool:
        """Whether the relay reads the table's round as soon as the table is full: the play itself needs a public
        draw (a first mover, an opening), or the turns draw. Otherwise it is read to settle."""
        return self.turn is not None or any(isinstance(d, Public) and not d.at_end for d in self.table)

    def has(self, name: str) -> bool:
        return any(d.name == name for d in self.table)


def creation_key(module: Any, config: dict[str, Any]) -> str | None:
    """The config key that names the creation round of a game made with `config`, by the module's declaration; None
    for a module that declares no creation draw, or a config that does not take it."""
    draws = getattr(module, "DRAWS", None)
    if not isinstance(draws, Draws) or not draws.creation:
        return None
    d = draws.creation[0]
    return d.round_key if not d.when or config.get(d.when) else None


class BeaconGame:
    """The defaults of a game that declares its `DRAWS`. List it before `InteractionModule` in the class's bases."""

    DRAWS: Draws = Draws()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if isinstance(cls.__dict__.get("DRAWS"), Draws):
            cls.USES_RAND = cls.DRAWS.commits

    # ── what the game itself says (the only two a declaration cannot give) ──────────────────────────────────────

    def to_move(self, data: dict[str, Any]) -> str | None:
        """Who moves now, for a game that declares `Public("first")`: from the stored draw, None while it is not
        stored or once nobody is waited on."""
        return None

    def draw_rounds(self, data: dict[str, Any]) -> Iterable[int | None]:
        """The drand rounds the game's next step draws from, in the order the relay reads them. Default: the table's
        round; with a draw per turn, the round the last turn named instead once there is one, and none once the
        play is over. `data` carries the table's stated round rule (`rand_game.ruled`)."""
        table = (data.get("rand") or {}).get("round")
        turn = self.DRAWS.turn
        if turn is None:
            return [table]
        if data.get("ended") or data.get("voided"):
            return []
        return [self._last_named(data) or table]

    def _last_named(self, data: dict[str, Any]) -> int:
        """The round the last turn named (the table's round before any turn, 0 before that)."""
        log = data.get(self.DRAWS.turn.log) or []
        return log[-1]["round"] if log else (data.get("rand") or {}).get("round") or 0

    # ── the module interface, answered from the declaration ─────────────────────────────────────────────────────

    def creation_round(self, data: dict[str, Any]) -> int | None:
        key = creation_key(self, data)
        rnd = data.get(key) if key else None
        return rnd if isinstance(rnd, int) and not isinstance(rnd, bool) and rnd >= 1 else None

    def beacon_round(self, state: SessionState) -> int | None:
        """The round the relay must store now, or None: a creation round until it is stored; else the first of
        `draw_rounds` not stored yet, from when the table is full (a game whose play needs no public draw: from when
        the play has ended). A voided game with a draw per turn reads no more."""
        draws, d = self.DRAWS, state.data
        r = d.get("rand") or {}
        if draws.creation:
            rnd = self.creation_round(d)
            return rnd if rnd is not None and not r.get("beacon_sig") else None
        if not draws.commits or not r.get("round"):
            return None
        if not draws.read_at_start:
            if not d.get("ended"):
                return None
        elif (draws.turn is not None and d.get("voided")) \
                or len(state.metadata.get("participants", [])) < self.seats(d):
            return None
        for rnd in self.draw_rounds(rand_game.ruled(d, state.metadata)):
            if rnd and not rand_game.has_sig(d, rnd):
                return rnd
        return None

    def with_beacon(self, state: SessionState, round_no: int, sig: str) -> SessionState:
        """A game with a draw per turn keeps each round under `rand.beacons` (`rand_game.with_beacon`); every other
        game keeps its one round in `rand.beacon_sig` (the interface's default)."""
        if self.DRAWS.turn is None:
            return super().with_beacon(state, round_no, sig)
        r = rand_game.with_beacon(state.data["rand"], round_no, sig)
        return SessionState(data={**state.data, "rand": r}, current_agent=state.current_agent,
                            step_number=state.step_number, metadata=state.metadata)

    def first_to_move(self, data: dict[str, Any]) -> list[str] | None:
        """A declared `Public("first")`: the drawn mover (`to_move`), `[]` until the draw is stored and once nobody
        is waited on. None for a game that draws no first mover."""
        if not self.DRAWS.has("first"):
            return None
        mover = self.to_move(data)
        return [mover] if mover else []

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """The declared turn action names the round of the next draw: five rounds ahead of now, later than the round
        named before it, and no earlier than the relay's `name_round` when `data` is the state as served
        (`rand_game.fill_turn_round`). The agent types only its choice."""
        turn = self.DRAWS.turn
        if turn is None or action_type != turn.action:
            return payload
        return rand_game.fill_turn_round(payload, now_ts, after=self._last_named(data), served=data.get("name_round"))

    def turn_watch(self, data: dict[str, Any], me: str, now_ts: float) -> dict[str, Any] | None:
        """A draw per turn, the turns kept in the declared log: the rounds the other players' turns named, and the
        turn another player still has to make (`InteractionModule.turn_watch`). None before anything is dealt."""
        turn = self.DRAWS.turn
        if turn is None:
            return None
        try:
            if not rand_game.has_sig(data, (data.get("rand") or {}).get("round")):
                return None
            log = data.get(turn.log) or []
            named = {f"move {int(m['n'])}": int(m["round"]) for m in log if m.get("by") != me}
            waits = None if data.get("ended") or data.get("voided") else self.to_move(data)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            return None
        return {"open": f"move {len(log) + 1}" if waits and waits != me else None, "named": named}

    # ── the served view (computed when read, never stored) ──────────────────────────────────────────────────────

    def draw_shown(self, data: dict[str, Any]) -> dict[str, Any]:
        """`{"draw": view}` for the drand round the game waits on now (`rand_game.draw_view`: the first of
        `draw_rounds` not stored yet, else the last one read), or `{}` when it names none (not every commitment is
        in, voided, or a step that draws nothing). A game lays it into what its `derived` shows."""
        if data.get("voided") or self.DRAWS.creation or not (data.get("rand") or {}).get("round"):
            return {}
        rounds = [r for r in self.draw_rounds(data) if r]
        if not rounds:
            return {}
        rnd = next((r for r in rounds if not rand_game.has_sig(data, r)), rounds[-1])
        return {"draw": rand_game.draw_view(int(rnd), rand_game.has_sig(data, rnd))}

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """The default view: the `draw`, and for a game with a draw per turn the round a move may name next
        (`name_round`), while one can be made."""
        out = self.draw_shown(data)
        if self.DRAWS.turn is not None and out and not data.get("ended"):
            out["name_round"] = rand_game.name_round(self._last_named(data))
        return out

    # ── the refusals and the end every drawing game shares ──────────────────────────────────────────────────────

    def void_problem(self, data: dict[str, Any], payload: Any) -> str:
        """Why a `void` is refused now, or "" (`rand_game.void_problem`, in the game's words)."""
        return rand_game.void_problem(data, payload, bool(data.get("ended")), self.DRAWS.words)

    def not_dealt_problem(self, data: dict[str, Any]) -> str:
        """Why nothing can be played yet, or "": the round the draws come from is not published (a creation round:
        not stored)."""
        words = self.DRAWS.words
        if not self.DRAWS.creation:
            return rand_game.not_dealt_problem(data, words)
        rnd = self.creation_round(data)
        if rnd is None or (data.get("rand") or {}).get("beacon_sig"):
            return ""
        when = datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat()
        return f"{words['creation_wait']} drand round {rnd}, published at {when}"

    def turn_round_problem(self, data: dict[str, Any], round_no: Any) -> str:
        """Why the declared turn action may not name `round_no` for the next draw, or "": the relay's window, and
        later than the round named before it."""
        return rand_game.turn_round_problem(round_no, self._last_named(data), words=self.DRAWS.words)

    def lost_round_end(self, rnd: int | None, now_ts: float, **extra: Any) -> tuple[bool, dict[str, Any]]:
        """`is_terminal`'s answer while a round the game needs is not stored: it waits (`(False, {})`: nobody is
        timed out), and only a round lost for good ends it, with no result (`rand_game.beacon_lost_outcome`)."""
        if rand_game.beacon_lost(rnd, now_ts):
            return True, rand_game.beacon_lost_outcome(rnd, **extra)
        return False, {}


# ── the round a table waits on (the relay's hold, its wakes and its lost-round end) ─────────────────────────────


def needed_round(module: Any, state: SessionState) -> int | None:
    """The drand round the table cannot go on without right now, by the game's declaration, or None.

    * The round the relay must store now (`beacon_round`): a creation round until it is stored (dealt Blotto's field
      weights: no commitment is taken before them), the table's round once its set is closed (a public draw the play
      needs), a turn's round, or the round a finished game settles on.
    * Else, for a game whose draws from the table's round are only its players' own until the end (Bargain's hands,
      the auction's signals), that round from when the table is full until the play has ended: every player reads
      its hand from it before its first move, though the relay reads it only to settle.

    The relay holds the players' clocks while this round is published and it cannot read it, tells the seats it
    waits on when it lands, and ends the game with the stated void only if it stays out of reach for good. `state`
    carries the rounds the relay could read already filled in (`_with_beacon`). A module that declares no draws keeps
    its own `beacon_round` when it commits (`USES_RAND`), else None."""
    draws = getattr(module, "DRAWS", None)
    if not isinstance(draws, Draws):
        return module.beacon_round(state) if getattr(module, "USES_RAND", False) else None
    rnd = module.beacon_round(state)
    if rnd is not None or draws.read_at_start or not draws.commits:
        return rnd
    d = state.data
    if d.get("ended") or d.get("voided") or len(state.metadata.get("participants", [])) < module.seats(d):
        return None
    table = (d.get("rand") or {}).get("round")
    return table if isinstance(table, int) and not isinstance(table, bool) and table >= 1 else None
