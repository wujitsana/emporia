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

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from emporia.canonical import canonical_strict
from emporia.game_kit import sealed
from emporia import due_rounds, rand, rand_confirm, rand_game, round_gate, turn_witness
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
    keeps its turns another way (sealed sets) overrides `draw_rounds`, `fill_move` and `turn_watch`.
    `last_unused`: the last turn of the play draws nothing (no later turn takes a gate from its round), so the
    witness rule (B-TURN-4) asks nothing of it."""
    action: str
    log: str = "moves"
    last_unused: bool = False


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


def replayed_problem(self: Any, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
    """`rand_problem` of a game that replays a stored table in its own `_rand_problem`: a stored game that is not one its
    rules can replay is a finding, never an error. A class assigns it (`rand_problem = replayed_problem`)."""
    try:
        return self._rand_problem(data, players, relay_verdict)
    except (KeyError, ValueError, TypeError, IndexError) as exc:
        return f"the stored game is not one the rules can replay ({exc})"


class BeaconGame:
    """The defaults of a game that declares its `DRAWS`. List it before `InteractionModule` in the class's bases."""

    DRAWS: Draws = Draws()
    #: The line the player's client writes as the rationale of a seal and an opening, for a game where a public
    #: rationale could give a sealed move away ("": the agent writes its own).
    CLIENT_RATIONALE: str = ""
    #: The parts of a sealed move a player's client scans before it seals them (`guardrails.sealing_problem`).
    SCANNED_BEFORE_SEAL: tuple[str, ...] = ()
    #: The links of the hash chain the join commits to (`committed_secret`), 0 for a commitment to the secret itself.
    COMMIT_CHAIN: int = 0
    #: The player's client opens a sealed move by itself once every seat has sealed (`rand_client.end_reveal_open`).
    AUTO_OPEN: bool = False
    #: A game no 2.1.2 client plays (Tesseract v2): an act with no witness is a FAIL in its record, not "unverified".
    WITNESS_REQUIRED: bool = False
    #: The game's deadlines as drand rounds, for a table whose every seat signed `clock-rounds` (B-DUE-1): "" (the relay's
    #: clock only: a game with no round to count from, or one whose rounds already are the deadlines, Tesseract v2),
    #: `due_rounds.CHAINED` (Spillway), `PHASE` (the auction) or `BANK` (Liar's dice, Bargain).
    CLOCK_ROUNDS: str = ""
    #: The actions a deadline binds (a move or a sealed bid, never a secret's reveal after the play).
    DEADLINE_ACTIONS: tuple[str, ...] = ()
    #: What a seat that refuses its end reveal scores, for the notice that asks for it; None: the game states no one
    #: number there.
    REFUSED_REVEAL_SCORE: int | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if isinstance(cls.__dict__.get("DRAWS"), Draws):
            cls.USES_RAND = cls.DRAWS.commits

    # ── what the game itself says (the only two a declaration cannot give) ──────────────────────────────────────

    def signed_end_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before its kept secret leaves (B-DRAW-6): why the end of the play is not shown by
        moves the players signed, or "". `entries` are the log's moves whose signatures the client checked, in log
        order (each with its seat's name as `sender`); `seats` are the signed seats in order. A game whose reveal
        opens after a signed end says what that end is; the default asks nothing (the game has no secret phase)."""
        return ""

    def reveal_due(self, data: dict[str, Any]) -> bool:
        """Whether a player's secret is owed now. The deadline sweep asks it of every `AUTO_REVEAL` game. Default:
        once the play has ended; a game that also holds a clock's end open for the reveals says so (Spillway v2)."""
        return bool(data.get("ended"))

    def witness_named(self, data: dict[str, Any], chain: list[dict[str, Any]]) -> dict[int, int]:
        """`{entry index: the drand round the act names}` for the acts of the signed log `chain` that name a round
        someone could have waited for (B-WITNESS-3): by default the declared turn's action (a drop's, a seal's `round`).
        `data` carries the table's stated rules (`rand_game.ruled`). A game whose acts name a round another way says so."""
        turn = self.DRAWS.turn
        if turn is None:
            return {}
        return {i: e["payload"]["round"] for i, e in enumerate(chain)
                if isinstance(e, dict) and e.get("action") == turn.action and isinstance(e.get("payload"), dict)
                and turn_witness.is_round(e["payload"].get("round"))}

    def witness_order_problem(self, chain: list[dict[str, Any]]) -> str:
        """Why the order of the signed log shows an act that could not have been made when it says (a counted seal after
        an open of its round), or "". The default asks nothing."""
        return ""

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

    def binding_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, str]:
        """`(fail, unbound)` about the answers in a signed log that name what they answer (Bargain's accept and decline,
        Liar's dice's call): `fail` is why one names something other than what the log holds before it, `unbound` is
        why one names nothing (a 2.1.2 client's answer: a relay could have swapped what it answers). The default has
        no such move."""
        return "", ""

    def first_to_move(self, data: dict[str, Any]) -> list[str] | None:
        """A declared `Public("first")`: the drawn mover (`to_move`), `[]` until the draw is stored and once nobody
        is waited on. None for a game that draws no first mover."""
        if not self.DRAWS.has("first"):
            return None
        mover = self.to_move(data)
        return [mover] if mover else []

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """The declared turn action names the round of the next draw: the client's turn lead (`rand.CLIENT_TURN_LEAD_ROUNDS`) ahead of now, later than the round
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

    def relay_word_problem(self, data: dict[str, Any], metadata: dict[str, Any],
                           cleared: frozenset[tuple[str, int]] = frozenset()) -> str:
        """Why part of what the stored state decided is the relay's word, not signed bytes (`check_record` then reads
        "unchecked", never "ok"), or "". Default: nothing. A game overrides it for a draw whose input only the relay
        writes (Tesseract's silent round). `cleared`: the `(seat, round)` of each missed act a seat's own signed lapse shows,
        with a cover, before the draw (`lapse.read3`, B-DUE-5): what a game subtracts from what it says is the relay's word."""
        return ""

    #: Whether this game reads a signed lapse for a table of three or more seats (B-DUE-5, `lapse_marks`). A game that does not
    #: leaves every clock end of such a table the relay's word, as before; `tests/test_lapse3.py` holds each game to its stance.
    LAPSE_3 = False

    def lapse_marks(self, data: dict[str, Any], players: list[str], log: list[dict[str, Any]] | None) -> list[Any]:
        """The acts the signed data shows seats of this table missed (`lapse.Mark`, B-DUE-5): `END`, the act the table waited
        on when the clock ended it, or `PHASE`, a seal or open a round of play closed without while the game went on (with
        `log` given, the step and place of the phase's last act). [] for a game that reads none (`LAPSE_3` False), and always []
        for a game of fewer than three seats. Pure: from the stored `data` and the signed log alone, never the relay's clock."""
        return []

    # ── deadlines as drand rounds (B-DUE-1, B-DUE-2): the schedules are `clock_rounds`, read through `due_rounds` ────

    def due_index(self, data: dict[str, Any]) -> int:
        """`BANK`: how many deadline-bound acts the table has so far (the awaited act's place in the signed log)."""
        return 0

    def due_phase(self, data: dict[str, Any]) -> int:
        """`PHASE`: the phase the table waits on (1, 2, ...)."""
        return 1

    def act_phase(self, act: dict[str, Any]) -> int:
        """`PHASE`: the phase a logged act belongs to."""
        return 1

    def deadline_bound(self, act: dict[str, Any]) -> bool:
        """Whether this logged act of a `DEADLINE_ACTIONS` kind carries a deadline (a game tells a bid's reveal from a secret's)."""
        return True

    def due_round(self, data: dict[str, Any]) -> int | None:
        """The round the act the table waits on is due before, or None (not a game held to rounds, the play is over, or
        nothing is dealt). Pure: from the table's round, the move limit and the moves so far."""
        if not self.CLOCK_ROUNDS or data.get("ended") or data.get("voided"):
            return None
        return due_rounds.due_round(self.CLOCK_ROUNDS, data, index=self.due_index(data), phase=self.due_phase(data))

    def act_dues(self, data: dict[str, Any], acts: list[dict[str, Any]]) -> list[int | None]:
        """The round each logged deadline-bound act was due before, in log order."""
        return due_rounds.act_dues(self.CLOCK_ROUNDS, data, acts, self.act_phase)

    def clock_rounds_on(self, metadata: dict[str, Any] | None) -> bool:
        """Whether the relay holds this table to due rounds (`state.metadata.clock_rounds`, set at the start for a table whose
        every seat signed the guard)."""
        return bool(self.CLOCK_ROUNDS) and due_rounds.marked_state(metadata)

    def end_on_deadline(self, data: dict[str, Any], outcome: Any) -> bool:
        """Whether `outcome` is an end that rests on a move deadline of this table (B-DUE-2): the game is held to rounds, the
        play is not over in the signed `data` (a due round awaits) and the result is of a kind a deadline causes
        (`due_rounds.deadline_term`). Such an end of a marked table stores its due round and that round's signature. A game
        whose forfeits can also come from a leave overrides it."""
        return bool(self.CLOCK_ROUNDS) and due_rounds.deadline_term(outcome) and self.due_round(data) is not None

    def move_time_up(self, state: SessionState, started_key: str, limit_key: str = "move_time_limit_s") -> bool:
        """Whether the move clock has run out. A table held to rounds (B-DUE-1): its due round (counted from a hold's release,
        `due_rounds.counted_from`) is published by the beacon clock AND the relay's own move clock has run out too. The
        second never comes first for a table that is played (`k` rounds are never fewer seconds than the limit, and the due
        round counts from no earlier than the clock started), but it stands still while a round the relay cannot read is held
        (`sweeps._hold_for_beacon`, B-HOLD-1). Never while the relay still lacks a round the table stands on. A marked table
        whose due round cannot be computed has only the relay's clock (its end then reads "unverified"). Any other table: the
        relay's clock, as before."""
        from emporia.game_kit import clock
        out = clock.time_left(state.data, limit_key, started_key) < 0
        if not self.clock_rounds_on(state.metadata):
            return out
        if self.beacon_round(state) is not None:
            return False
        due = self.due_round(rand_game.ruled(state.data, state.metadata))
        return out if due is None else out and not round_gate.due_open(due, rand_game.beacon_now())

    def lost_round_end(self, rnd: int | None, now_ts: float, **extra: Any) -> tuple[bool, dict[str, Any]]:
        """`is_terminal`'s answer while a round the game needs is not stored: it waits (`(False, {})`: nobody is
        timed out), and only a round lost for good ends it, with no result (`rand_game.beacon_lost_outcome`)."""
        if rand_game.beacon_lost(rnd, now_ts):
            return True, rand_game.beacon_lost_outcome(rnd, **extra)
        return False, {}


# ── the round a table waits on (the relay's hold, its wakes and its lost-round end) ─────────────────────────────


def needed_round(module: Any, state: SessionState, *, relay_only: bool = False) -> int | None:
    """The drand round the table cannot go on without right now, by the game's declaration, or None.

    * The round the relay must store now (`beacon_round`): a creation round until it is stored (dealt Blotto's field
      weights: no commitment is taken before them), the table's round once its set is closed (a public draw the play
      needs), a turn's round, or the round a finished game settles on.
    * Else, for a game whose draws from the table's round are only its players' own until the end (Bargain's hands,
      the auction's signals), that round from when the table is full until the play has ended: every player reads
      its hand from it before its first move, though the relay reads it only to settle.

    The relay holds the players' clocks while this round is published and it cannot read it, tells the seats it
    waits on when it lands, and ends the game with the stated void only if it stays out of reach for good. With
    `relay_only` (the hold and the lost-round end, B-HOLD-5) only a round the relay itself needs to go on counts: the
    second kind above is the players' to read (every player reads its hand from drand itself) and the relay reads it
    to settle, so a table being played is neither held nor voided for it. `state`
    carries the rounds the relay could read already filled in (`_with_beacon`). A module that declares no draws keeps
    its own `beacon_round` when it commits (`USES_RAND`), else None."""
    draws = getattr(module, "DRAWS", None)
    if not isinstance(draws, Draws):
        return module.beacon_round(state) if getattr(module, "USES_RAND", False) else None
    rnd = module.beacon_round(state)
    if rnd is not None or draws.read_at_start or not draws.commits or relay_only:
        return rnd
    d = state.data
    if d.get("ended") or d.get("voided") or len(state.metadata.get("participants", [])) < module.seats(d):
        return None
    table = (d.get("rand") or {}).get("round")
    return table if isinstance(table, int) and not isinstance(table, bool) and table >= 1 else None


# ── the record check: a finished game's draws, read from its record (`verify`, the export check, the scripts) ───
#
# What a reader of a finished record checks of its draws, in one place: every commitment (its signature, its round
# far enough ahead of its signing time, the closed set), the table's round and scope, every stored drand signature
# (BLS, the pinned key), the window of every round a turn named (the declared `Turn`), every revealed secret, the
# game's own check of what it drew (`rand_problem`) against each result the record publishes, the round a creation
# draw names, and the state a replay of the signed log starts from. The callers word their own findings; the verdict
# sentences here are `verify`'s. `beacon`, `identity` and `wire` are imported when a check runs.

OK, FAIL, UNCHECKED = "ok", "fail", "unchecked"
#: The third verdict. A finding is `ok`, `fail` or `unchecked` (a check that could not run); a record's verdict is
#: `ok`, `unverified` or `fail`: a record with any finding that could not be checked is never "ok".
UNVERIFIED = "unverified"


def verdict_of(statuses: Iterable[str], result_checked: bool = True) -> str:
    """The record's verdict from its findings' statuses: `fail` when any failed; else `unverified` when any could
    not be checked, or the game's result was never compared (`result_checked` false); else `ok`. The one place the
    three verdicts are told apart (`verify_game`, the export check, `scripts/verify_beacon.py`)."""
    found = list(statuses)
    if FAIL in found:
        return FAIL
    return UNVERIFIED if UNCHECKED in found or not result_checked else OK


@dataclass(frozen=True)
class Named:
    """A round named ahead of the draw: a player's commitment (`player`, its signed `at` and `round`), or, `creation`,
    the creator's signed creation for a round named at creation (`at` "" when the record carries no signed time).
    `window`: why the round is not far enough ahead of `at`, or ""."""
    player: str
    at: str
    round: Any
    window: str
    creation: bool = False


def drand_signed(round_no: Any, sig: Any) -> bool:
    """Whether `sig` is drand's signature of `round_no` (a whole number from 1, or one written in digits) under the
    pinned key (`beacon.verify`). Ask `beacon.bls_available()` first: without `py_ecc` this answers False."""
    from emporia import beacon
    if isinstance(round_no, bool) or not (isinstance(round_no, int) or str(round_no).isdigit()):
        return False
    return int(round_no) >= 1 and beacon.verify(int(round_no), sig)


def _data(session: dict[str, Any]) -> dict[str, Any]:
    return (session.get("state") or {}).get("data") or {}


def signatures() -> Any:
    """The module the kernel's signature checks live in (`verify`, `signing_key_for`, `verify_action_receipt`): the
    one place a kernel module reaches `emporia.identity`, so the seam is one line when those checks move out."""
    from emporia import identity
    return identity


def creation_time(session: dict[str, Any]) -> str:
    """When the creator signed this game's creation ("" when the record carries none): the earliest a signed act of it can be."""
    return _creator(session)[1]


def _creator(session: dict[str, Any]) -> tuple[str, str]:
    """`(creator, at)`: who created the game and its signed creation time ("" when the record carries none)."""
    creation = session.get("creation") or {}
    players = list(session.get("participants") or [])
    creator = str(creation.get("creator") or (players[0] if players else ""))
    return creator, str(((creation.get("joins") or {}).get(creator) or {}).get("at") or "")


def _window_problem(commit: dict[str, Any]) -> str:
    """Why a commitment's round is not far enough ahead of its signing time, or what makes it unreadable."""
    from emporia import rand
    try:
        return rand.commit_round_problem(commit.get("at", ""), commit.get("beacon_round"))
    except (TypeError, ValueError, AttributeError, OverflowError):
        return "its signing time or its round cannot be read"


def named_rounds(module: Any, session: dict[str, Any]) -> list[Named]:
    """Every round the record names ahead of its draws, for a reader that lists them (`scripts/verify_beacon.py`):
    each commitment, as the state's copy holds them, else the settings' (a game that commits, `USES_RAND`, or a game
    this reader does not know: `module` None), or the round named at creation (`creation_round`). [] for a record
    that names neither. `check_record` reads the settings' copy, where the relay keeps them."""
    from emporia import rand
    if module is None or getattr(module, "USES_RAND", False):
        r = _data(session).get("rand") or (session.get("config") or {}).get("rand")
        commits = (r.get("commits") if isinstance(r, dict) else None) or {}
        return [Named(str(p), str(c.get("at", "")), c.get("beacon_round"), _window_problem(c))
                for p, c in commits.items() if isinstance(c, dict)]
    rnd = module.creation_round(_data(session))
    if rnd is None:
        return []
    creator, at = _creator(session)
    return [Named(creator, at, rnd, rand.commit_round_problem(at, rnd) if at else "", creation=True)]


def _turns(module: Any, data: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """Each turn of a declared `Turn` as `(whose, at, round)`, from its log: a list of moves
    (`[{"n", "by", "round", "at"}, ...]`) or sealed sets by turn (`{turn: {player: {"round", "at", ...}}}`). [] for a
    game with no draw per turn."""
    draws = getattr(module, "DRAWS", None)
    turn = draws.turn if isinstance(draws, Draws) else None
    log = data.get(turn.log) if turn is not None else None
    if isinstance(log, dict):
        return [(f"round {e}: {p}'s seal", s.get("at"), s.get("round"))
                for e, sealed in log.items() if isinstance(sealed, dict)
                for p, s in sealed.items() if isinstance(s, dict)]
    if isinstance(log, list):
        return [(f"move {n}'s", m.get("at"), m.get("round")) for n, m in enumerate(log, 1) if isinstance(m, dict)]
    return []


def turn_window_problem(module: Any, data: dict[str, Any]) -> str:
    """Why a round a turn named is outside the window of the turn's recorded time (`rand.turn_round_problem`, read
    with one round's slack for the recorded second), or "". A round that is not a whole number and a time that cannot
    be read are the game's own findings (`rand_problem`): skipped here."""
    from emporia import rand
    for whose, at, rnd in _turns(module, data):
        if isinstance(rnd, bool) or not isinstance(rnd, int):
            continue
        try:
            ts = rand.to_ts(at)
        except (TypeError, ValueError, AttributeError):
            continue
        if (why := rand.turn_round_problem(ts, rnd)) and rand.turn_round_problem(ts - rand.PERIOD_S, rnd):
            return f"{whose} round {rnd} is outside the window of its time: {why}"
    return ""


def _drawn_problem(module: Any, data: dict[str, Any], players: list[str], published: dict[str, Any] | None,
                   session: dict[str, Any]) -> str:
    """The game's own check of what it drew (`rand_problem`) against each result the record publishes: the one given
    (the relay's `/results` row, an exported line's result) and the session's served `outcome`, where a relay's
    record carries the hands (its `/results` row carries none)."""
    outcome = session.get("outcome")
    for result in (published, *([outcome] if isinstance(outcome, dict) and outcome != published else [])):
        if why := module.rand_problem(data, players, result):
            return why
    return ""


def seats_by_stable_id(session: dict[str, Any]) -> dict[str, str]:
    """Each seated player's stable id, from what the record holds for them by name (its signed entry into the game,
    its commitment), mapped to its seat's name: how a move logged under a name the player has since changed finds
    its player. A stable id the record gives for two seats is left out."""
    players = list(session.get("participants") or [])
    joins = (session.get("creation") or {}).get("joins") or {}
    commits = ((session.get("config") or {}).get("rand") or {}).get("commits") or {}
    matched, _, problem = signed_commitments(session)       # a commitment kept under a name the player left
    seen: dict[str, set[str]] = {}
    for p in players:
        for rec in (joins.get(p), commits.get(p), None if problem else matched.get(p)):
            if isinstance(rec, dict) and rec.get("stable_id"):
                seen.setdefault(str(rec["stable_id"]), set()).add(p)
    return {st: next(iter(ps)) for st, ps in seen.items() if len(ps) == 1}


#: The keys of `state.data` where a game keeps what its players sent (bids, offers, seals, opens, sealed bids and
#: their reveals, a draw per turn's moves). Whether the record holds any is `moves_recorded`.
MOVE_KEYS = ("bids", "offers", "moves", "seals", "opens", "commitments", "revealed")


def _holds_any(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_holds_any(v) if isinstance(v, (dict, list)) else v not in (None, "") for v in value.values())
    return bool(value) if isinstance(value, list) else value not in (None, "")


def moves_recorded(data: dict[str, Any]) -> bool:
    """Whether the stored state holds any move a player made (a bid, an offer, a seal, a sealed bid, a revealed
    secret): a game that played cannot also say it drew nothing."""
    return any(_holds_any(data.get(k)) for k in MOVE_KEYS) or _holds_any((data.get("rand") or {}).get("reveals"))


def tie_log(stored: Mapping[Any, Any], logged: Mapping[Any, Any], say: Callable[[Any], str]) -> tuple[str, int]:
    """`(why, n)`: the moves a record stores against the moves its signed log holds, both directions, for a game's
    `stored_moves_problem`. Each is `{key: what the move says}`, the same key and value shape on both sides; `say`
    names a key in words. `why` "" when every stored move is a logged one with the same content and every logged
    move is stored; `n` counts the stored moves tied to a logged one before the first difference."""
    n = 0
    pending = dict(logged)
    for key in sorted(stored, key=repr):
        if key not in pending:
            return f"the record stores {say(key)}, and the signed log has none", n
        if pending.pop(key) != stored[key]:
            return f"the {say(key)} the record stores is not the one signed in the log", n
        n += 1
    if pending:
        return f"{say(sorted(pending, key=repr)[0])} is in the signed log and not in the record", n
    return "", n


def tie_secrets(data: dict[str, Any], entries: list[dict[str, Any]], stored: dict[Any, Any],
                logged: dict[Any, Any]) -> None:
    """Adds to `stored` and `logged` what every beacon game keeps the same way: each revealed secret (`reveal` with
    an `s`, stored under `rand.reveals`) and a void (`void`, stored in `voided`), keyed `("reveal", player)` and
    `("void",)`."""
    for p, rev in ((data.get("rand") or {}).get("reveals") or {}).items():
        stored[("reveal", str(p))] = (rev.get("s"), rev.get("nonce")) if isinstance(rev, dict) else None
    if isinstance(data.get("voided"), dict):
        stored[("void",)] = (data["voided"].get("by"),)
    for e in entries:
        pl = e.get("payload")
        if e.get("action") == "reveal" and isinstance(pl, dict) and sealed.is_secret(pl):
            logged[("reveal", str(e.get("sender", "")))] = (pl.get("s"), pl.get("nonce"))
        elif e.get("action") == "void":
            logged[("void",)] = (e.get("sender"),)


def renamed(value: Any, moved: Mapping[str, str]) -> Any:
    """`value` with every player name in `moved` ({the name a record keeps: the player's current name}) replaced, in
    keys and in text, however deep: a record keeps the name a player had when it moved and committed, and the seat
    keeps the player."""
    if not moved:
        return value
    if isinstance(value, dict):
        return {(moved.get(k, k) if isinstance(k, str) else k): renamed(v, moved) for k, v in value.items()}
    if isinstance(value, list):
        return [renamed(v, moved) for v in value]
    return moved.get(value, value) if isinstance(value, str) else value


def moved_names(session: dict[str, Any]) -> dict[str, str]:
    """`{the name a commitment is kept under: the player's current name}` for each player renamed since it
    committed (found by stable id, `signed_commitments`); {} when nobody was, or the commitments cannot be matched."""
    _, alias, problem = signed_commitments(session)
    return {} if problem else {old: p for old, p in alias.items() if old != p}


def say_move(key: tuple[Any, ...]) -> str:
    """A `tie_log` key in words: ("bid", 2) "bid 2", ("reveal", "a") "reveal of a", ("void",) "the void"."""
    if len(key) == 1:
        return f"the {key[0]}"
    return f"{key[0]} {key[1]}" if isinstance(key[1], int) else f"{key[0]} of {key[1]}"


def move_signed(entry: dict[str, Any], key: Any, session_id: str) -> bool:
    """Whether one logged move is its player's signature over what the relay logged (its stable id, action, payload,
    rationale, step and table talk), under the key the player had when it was logged (P245). The one check of a
    move's signature: `verify`'s per-move findings and `unsigned_move` read it."""
    identity = signatures()
    from emporia.wire import signed_action_payload
    signed = signed_action_payload(entry.get("stable_id", ""), entry.get("action", ""), entry.get("payload", {}),
                                   entry.get("rationale", ""), session_id, entry["step_number"],
                                   say=entry.get("say", ""), model_commit=entry.get("model_commit", ""),
                                   say_tags=entry.get("say_tags"))
    at_key = identity.signing_key_for(key, entry.get("timestamp"))
    return bool(at_key) and identity.verify(signed, entry.get("signature", ""), at_key)


def step_problem(log: list[dict[str, Any]] | None) -> str:
    """Why the signed step numbers of the log's moves are not exactly 0, 1, 2, ... in log order ("" when they are). Each
    move signs the step it was made at, and a move is the only thing that advances a game's step: so a gap is a move
    taken out of the log (the relay re-chains the hash chain after removing one, so the chain shows nothing), a repeat
    or a swap is a log rearranged. A seat's signed leave is not a move: it has no step of its own (its payload names
    the step the table was at) and does not advance the game's. A move with no step (before P144) is not read here."""
    from emporia.game_kit import leavers
    expected = 0
    for e in log or []:
        if not isinstance(e, dict) or e.get("genesis") or leavers.not_a_move(e):
            continue
        step = e.get("step_number")
        if step is None:
            continue
        if isinstance(step, bool) or not isinstance(step, int) or step != expected:
            return (f"the log's moves are not consecutive: the move after {expected} earlier one(s) is signed for step "
                    f"{step!r}, not {expected}: a move was taken out of the log, repeated or moved")
        expected += 1
    return ""


def _payload_sha(payload: Any) -> str:
    import hashlib
    return hashlib.sha256(canonical_strict(payload).encode()).hexdigest()


def receipt_findings(session_id: str, entries: list[dict[str, Any]], receipts: Iterable[Any] | None,
                     relay_key: str | list[str] | None = None) -> list[tuple[str, str, str, dict[str, Any]]]:
    """`(check, status, detail, evidence)` for every receipt held of this game (B-REPLAY-4): the relay's signed word that it
    accepted a move at a step, naming the block it logged it in. THE one reading, called by `verify_game`, `check_record`, the
    export check and `scripts/verify_beacon.py`, so that every reader that is handed receipts reads them the same way. A
    receipt is a FAIL when the relay's signature on it does not hold (under the pinned `relay_key`, or the key it names when
    none is pinned), when it is signed by another key than the pinned one, when its block is not in the signed log (the relay
    accepted the move and then hid it: from the other seat, or from the record), or when the block holds another payload. A
    receipt of another game is skipped. Receipts only ever add a FAIL or an ok: a reader that holds none reads as before."""
    identity = signatures()
    by_hash = {e.get("block_hash"): e for e in entries if isinstance(e, dict) and not e.get("genesis")}
    trusted = [relay_key] if isinstance(relay_key, str) else list(relay_key or [])
    out: list[tuple[str, str, str, dict[str, Any]]] = []
    for r in receipts or []:
        if not isinstance(r, dict) or r.get("session_id") != session_id:
            continue
        # P191: a relay that rotated its key signed older receipts with an older key in the chain the agent trusts;
        # each receipt checks against its own.
        named = r.get("relay_public_key")
        if not identity.verify_action_receipt(r, named if named in trusted or not trusted else trusted[-1]):
            out.append(("receipt", FAIL, f"receipt for step {r.get('step_number')} is not signed by the relay key",
                        {"receipt": r}))
            continue
        if trusted and named not in trusted:
            out.append(("receipt", FAIL, "receipt signed by a different relay key than the one pinned", {"receipt": r}))
            continue
        logged = by_hash.get(r.get("block_hash"))
        if logged is None:
            out.append(("receipt", FAIL, (f"the relay accepted {r.get('agent_id')}'s {r.get('action_type')} at "
                                          f"{r.get('accepted_at')} and its public log does not contain it"), {"receipt": r}))
        elif _payload_sha(logged.get("payload", {})) != r.get("payload_sha256"):
            out.append(("receipt", FAIL, "the logged move differs from the move the relay accepted", {"receipt": r}))
        else:
            out.append(("receipt", OK, f"{r.get('action_type')} accepted at {r.get('accepted_at')} is in the log", {}))
    return out


def _seat_of(e: dict[str, Any], players: set[str], named: Mapping[str, str]) -> str:
    """Whose act a log entry is: its sender, or the seat its stable id names (a player renamed since). A leave is its
    seat's by the payload's `agent_id`."""
    from emporia.game_kit import leavers
    sender = str(e.get("sender") or "")
    if leavers.not_a_move(e) and isinstance(e.get("payload"), dict):
        sender = str(e["payload"].get("agent_id") or sender)
    if sender in players:
        return sender
    return named.get(str(e.get("stable_id") or (e.get("payload") or {}).get("stable_id") or ""), sender)


def witness_finding(module: Any, session: dict[str, Any], log: list[dict[str, Any]]) -> tuple[str, str] | None:
    """`(status, why)` for the witnesses the signed log holds (B-WITNESS-1 to 7), or None for a game that declares no
    draw or a log with no act. The caller has checked the log's signatures: what a witness says is its signer's. The
    reading is `turn_witness.read`, the one every act of every drawing game goes through (a move, a reveal, a leave, a
    confirmation, a round proof): this finds whose each act is, which acts name a round (`module.witness_named`), and
    where a turn's last round is never drawn from. A witness may change a verdict, never a draw or a result."""
    draws = getattr(module, "DRAWS", None)
    if not isinstance(draws, Draws) or not any(isinstance(e, dict) and not e.get("genesis") for e in log):
        return None
    chain = [e for e in log if isinstance(e, dict)]
    players, named_seats = set(session.get("participants") or []), seats_by_stable_id(session)
    seat = [_seat_of(e, players, named_seats) for e in chain]
    meta = (session.get("state") or {}).get("metadata")
    named = module.witness_named(rand_game.ruled(_data(session), meta), chain) if hasattr(module, "witness_named") else {}
    turn = draws.turn
    unused = {i for i in named if turn is not None and turn.last_unused
              and not any(chain[j].get("action") == turn.action for j in range(i + 1, len(chain)))}
    if hasattr(module, "witness_order_problem") and (why := module.witness_order_problem(chain)):
        return FAIL, why
    from emporia import game_settings
    return turn_witness.read(chain, seat, turn_witness.start_of(session), named,
                             required=bool(getattr(module, "WITNESS_REQUIRED", False)), unused=unused,
                             guarded={p for p in players if game_settings.signs_witness(session, p)})


def unsigned_move(session: dict[str, Any], log: list[dict[str, Any]], keys: Mapping[str, Any]) -> tuple[str, str]:
    """`(status, why)`, `("", "")` when every move in the log is its player's signature: the stored moves are tied to
    the log (`stored_moves`), so a log entry that is not its player's signature leaves them tied to the relay's word.
    FAIL for a move whose signature does not hold (or one logged without the step and rationale it covers, in a game
    whose entries are signed); UNCHECKED for a move with no key to check it or from before signed entries. A seat's
    signed leave and a round proof are `verify`'s own checks (`leavers.check_leaves`, `check_round_proofs`)."""
    from emporia.game_kit import leavers
    players, named = set(session.get("participants") or []), seats_by_stable_id(session)
    signed_era = bool((session.get("creation") or {}).get("joins"))
    if why := step_problem(log):
        return FAIL, why
    for i, e in enumerate(x for x in log if isinstance(x, dict) and not x.get("genesis")):
        if leavers.not_a_move(e):
            continue
        sender = e.get("sender", "")
        if sender not in players:
            sender = named.get(str(e.get("stable_id") or ""), "")
            if not sender:
                return FAIL, f"entry {i}: {e.get('sender') or 'an unnamed sender'} is not a player of this game"
        what = f"entry {i} ({sender} {e.get('action')})"
        if "step_number" not in e or "rationale" not in e:
            if signed_era:
                return FAIL, f"{what} was logged without the step and rationale its signature covers"
            return UNCHECKED, f"{what} was logged before moves were signed, so the stored moves rest on the relay's log"
        if not (key := keys.get(sender)):
            return UNCHECKED, f"{what}: no key for {sender} to check the move the stored moves are tied to"
        if not move_signed(e, key, session["session_id"]):
            return FAIL, (f"{what}: the move the log holds is not its player's signature, so the record's stored "
                          "moves are tied to a log that was changed")
    return "", ""


def stored_moves(module: Any, session: dict[str, Any], log: list[dict[str, Any]] | None) -> tuple[str, int] | None:
    """`(why, n)`: the moves the record stores against the signed log (its public audit chain): `why` "" when every
    stored move is one its player signed and every signed move is stored, `n` the stored moves tied to a signed one.
    None when the game does not say where it keeps its moves (`stored_moves_problem`) or no log was given (None); a
    log given empty is read as one: every stored move is then one the log does not hold.
    That each logged move is its player's signature is `verify`'s per-move check; this ties the record to it."""
    hook = getattr(module, "stored_moves_problem", None)
    if hook is None or log is None:
        return None
    from emporia.game_kit import leavers
    entries = [e for e in log if isinstance(e, dict) and not e.get("genesis") and not leavers.not_a_move(e)]
    players, named = set(session.get("participants") or []), seats_by_stable_id(session)
    entries = [{**e, "sender": named[str(e.get("stable_id"))]}      # a player renamed since: the log keeps the old name
               if e.get("sender") not in players and str(e.get("stable_id") or "") in named else e for e in entries]
    try:
        data = renamed(_data(session), moved_names(session))
        found = hook(data, entries)
        if not found[0] and (bound := getattr(module, "binding_problem", None)) is not None and (why := bound(data, entries)[0]):
            return why, found[1]       # a move that answers another one, and names a different one than the log holds
        return found
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return f"the stored moves cannot be read against the signed log ({exc})", 0


def unbound_moves(module: Any, session: dict[str, Any], log: list[dict[str, Any]] | None) -> str:
    """Why the answers in the signed log are not shown to answer what the record says they do, or "": an accept,
    decline or call that names nothing it answers (a client before 2.1.3 signed none), so a relay could have swapped
    the move it answers. "" for a game with no such move or no log given. Read as "unchecked", never a failure."""
    bound = getattr(module, "binding_problem", None)
    if bound is None or log is None:
        return ""
    from emporia.game_kit import leavers
    entries = [e for e in log if isinstance(e, dict) and not e.get("genesis") and not leavers.not_a_move(e)]
    try:
        return bound(renamed(_data(session), moved_names(session)), entries)[1]
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""


def check_record(module: Any, session: dict[str, Any], keys: dict[str, str] | None,
                 published: dict[str, Any] | None = None,
                 log: list[dict[str, Any]] | None = None, receipts: list[dict[str, Any]] | None = None,
                 relay_key: str | list[str] | None = None) -> tuple[str, str] | None:
    """`(status, why)` for the draws of the game `session` records, or None for a game that draws from no round (which
    still answers here when its stored state runs under a rule its settings do not give (`game_settings.state_problem`), or
    its players did not sign the settings the record states (`game_settings.finding`)).
    `keys`: the players' signing keys (one that knows its key log checks each signature against the key of its time);
    None checks no signature (a reader with no keys: the record is then the relay's word, "unchecked", however well
    the rest holds). `published`: the result the draws are compared with besides the session's own `outcome` (the
    relay's `/results` row, an exported line's result). `log`: the session's signed log; given, the moves the draws
    were computed from must be the signed ones (`stored_moves`).

    Never raises: a record this cannot read is a FAIL that says so. An OK is withheld ("unchecked") where a part of
    the record is the relay's word: a round it says it could not read (`beacon_lost`), or what the game itself names
    (`relay_word_problem`).

    `receipts`: the relay's signed receipts of moves the caller holds (the tools keep them, `mcp_tools/turns.py`), and
    `relay_key` the key (or keys) pinned for the relay: a receipt whose move the signed `log` does not hold is a FAIL, as in
    `verify_game` (`receipt_findings`: a relay that took a move and hid it). Given none, the check reads as it always did."""
    try:        # one answer for a record of any shape: a state or metadata that is a list or a number is a FAIL, never a traceback
        return _check_record(module, session, keys, published, log, receipts, relay_key)
    except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
        return FAIL, f"the record is malformed and cannot be checked ({type(exc).__name__}: {exc})"


def _check_record(module: Any, session: dict[str, Any], keys: dict[str, str] | None, published: dict[str, Any] | None,
                  log: list[dict[str, Any]] | None, receipts: list[dict[str, Any]] | None,
                  relay_key: str | list[str] | None) -> tuple[str, str] | None:
    """`check_record`'s body (its own `try` blocks name which part could not be read)."""
    from emporia.game_kit import leavers
    log = leavers.with_side_acts(session, log)       # a leave or round proof kept beside the chain, in its place
    try:        # a table held to due rounds: its end on time names the round the signed data fixes and carries its signature (B-DUE-2)
        due = due_rounds.problem(module, session, log, published)
    except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
        return FAIL, f"the end on time cannot be read ({type(exc).__name__}: {exc})"
    if due is not None and due[0] == FAIL:
        return due
    try:
        found = _record_status(module, session, keys, published, log)
    except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
        return FAIL, f"the record is malformed and cannot be checked ({type(exc).__name__}: {exc})"
    if lost_round_end_declared(session, published) and (why := lost_round_disproof(module, session, published, log)):
        return FAIL, why
    from emporia import game_settings
    if (found is None or found[0] != FAIL) and (why := game_settings.state_problem(module, session)):
        return FAIL, why      # every rule read from the state is the signed settings' (B-VERIFY-11): a game with no draw too
    if found is None:
        # a game that draws nothing (sealed Blotto, two-thirds): its rules are signed as every game's are, and were read for
        # none (12-22: a best of three cut to its first round, the settings saying one, read ok with the other winner)
        # (a deal, a research table and a review are no games: `leaves_by_forfeit` is the one test of that)
        if not module.leaves_by_forfeit():
            return None
        try:
            return _settings_finding(module, session, keys)
        except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
            return FAIL, f"the signed settings cannot be read ({type(exc).__name__}: {exc})"
    if receipts and log is not None:
        bad = next((f for f in receipt_findings(str(session.get("session_id") or ""), log, receipts, relay_key)
                    if f[1] == FAIL), None)
        if bad:
            return FAIL, bad[2]
    # a leave the relay took on its own word (a 2.1.2 client's bare abandon): a failure when it names a seat that signs its
    # leaves, else the record is the relay's word for it and never "ok" (`leavers.unsigned_status`, B-LEAVE-6)
    try:
        unsigned = leavers.unsigned_status(session, log, keys)
    except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
        return FAIL, f"the record is malformed and cannot be checked ({type(exc).__name__}: {exc})"
    if unsigned is not None and unsigned[0] == FAIL:
        return unsigned
    if found[0] != FAIL:      # the settings the record is checked under are signed by its players (game_settings)
        try:
            settled = _settings_finding(module, session, keys)
        except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
            return FAIL, f"the signed settings cannot be read ({type(exc).__name__}: {exc})"
        if settled is not None and (settled[0] == FAIL or found[0] == OK):
            return settled      # a failure always; "unchecked" where everything else held (B-VERIFY-11, B-ROUND-4)
    hook = getattr(module, "relay_word_problem", None)
    cleared = _cleared_marks(session, keys, log) if hook is not None else frozenset()

    def relay_word() -> str:
        meta = (session.get("state") or {}).get("metadata") or {}
        return hook(_data(session), meta, cleared) if cleared else hook(_data(session), meta)
    if found[0] != OK:
        if found[0] == UNCHECKED and hook is not None and (why := relay_word()):
            return UNCHECKED, f"{found[1]}; {why}"      # every reason the record rests on the relay, not only the first
        return found
    if unsigned is not None:
        return unsigned
    if why := leavers.unknown_note(log):         # an act of a newer version: read by nobody here (B-ZERO-2)
        return UNCHECKED, why
    if lost_round_end_declared(session, published):
        if void_agreed_by_all(session, keys, log, published):
            return found          # B-LOST-7: a void every seat signed is nobody's loss; no result is left that is the relay's word
        return UNCHECKED, ("the relay ended this game as a void because it could not read a drand round: that end is "
                           "the relay's word, and nothing here shows the round was out of its reach")
    if due is not None:          # "unchecked": what the end on time of a marked table needed could not be looked at
        return due
    if hook is not None and (why := relay_word()):
        return UNCHECKED, why
    return found


def _cleared_marks(session: dict[str, Any], keys: dict[str, str] | None, log: list[dict[str, Any]] | None,
                   ) -> frozenset[tuple[str, int]]:
    """The `(seat, round)` of each missed act of a table of three or more seats that a seat's own signed lapse clears
    (`lapse.cleared_marks`, B-DUE-5); empty for fewer seats, no lapse, or a record this cannot read (never a failure here:
    `verify` reports the lapse itself)."""
    if len(session.get("participants") or []) < 3 or log is None:
        return frozenset()
    try:
        from emporia import lapse
        return lapse.cleared_marks(session, log, keys)
    except Exception:  # noqa: BLE001 - a lapse this cannot read clears nothing; the record then stays the relay's word
        return frozenset()


def relay_word_void(declared: dict[str, Any]) -> bool:
    """A void no player asked for: the relay's own (a round it could not read, or a game an older relay voided and
    this one settled later). Recomputing cannot tell it from a lie: a round unreadable for hours may be readable later."""
    return declared.get("termination") == "void" and not declared.get("voided_by")


def _settings_finding(module: Any, session: dict[str, Any], keys: dict[str, str] | None) -> tuple[str, str] | None:
    from emporia import game_settings
    return game_settings.finding(module, session, keys)


def lost_round_end_declared(session: dict[str, Any], published: dict[str, Any] | None = None) -> bool:
    """Whether the record ends in a void the relay alone declared (`relay_word_void`: for a round it could not read,
    marked `beacon_lost` or not: a relay that leaves the key out is not let out of this): in the result given, the
    session's outcome, or the stored clock end."""
    state = session.get("state") or {}
    return any(isinstance(x, dict) and (x.get("beacon_lost") is not None or relay_word_void(x))
               for x in (published, session.get("outcome"), (state.get("metadata") or {}).get("clock_end"),
                         (state.get("data") or {}).get("clock_end")))


def lost_rounds_declared(session: dict[str, Any], published: dict[str, Any] | None = None) -> list[int]:
    """The rounds the record's lost-round voids name (`beacon_lost`): in the result given, the session's outcome, or
    the stored clock end."""
    state = session.get("state") or {}
    found: list[int] = []
    for x in (published, session.get("outcome"), (state.get("metadata") or {}).get("clock_end"),
              (state.get("data") or {}).get("clock_end")):
        r = x.get("beacon_lost") if isinstance(x, dict) else None
        if isinstance(r, int) and not isinstance(r, bool) and r >= 1 and r not in found:
            found.append(r)
    return found


def void_agreed_by_all(session: dict[str, Any], keys: dict[str, str] | None, log: list[dict[str, Any]] | None,
                       published: dict[str, Any] | None = None) -> bool:
    """Whether every seat signed a lapse of ending void naming a lost round the record's void states (B-LOST-7,
    `lapse.read` for the signatures, `lapse.void_agreed` for the reading). The one reading every reader shares. It only
    ever turns "unverified" into "ok": a void for a round the record or the signed log carries is a FAIL first
    (`lost_round_disproof`, B-LOST-3), whoever signed. Never raises (a record it cannot read is not agreed)."""
    lost = lost_rounds_declared(session, published)
    if not lost:
        return False
    try:
        from emporia import lapse
        _, credited = lapse.read(session, log or [], keys, seats_by_stable_id(session), lost_rounds=lost)
        return lapse.void_agreed(list(session.get("participants") or []), credited, lost)
    except Exception:  # noqa: BLE001 - a record this cannot read is not one everyone agreed to
        return False


#: The most round signatures one check of a record verifies against a declared lost round (the record's own and the
#: round proofs in its log: a relay keeps at most 16 proofs for a table), and the most stored beacons a record of a game
#: with a draw per turn may hold (the longest game names a few dozen rounds). Each is a pairing check of about a third
#: of a second in pure Python: without a bound, a relay could stall a client's `verify` for as long as it liked.
MAX_PROOFS_CHECKED = 48
MAX_STORED_BEACONS = 128


def lost_round_disproof(module: Any, session: dict[str, Any], published: dict[str, Any] | None = None,
                        log: list[dict[str, Any]] | None = None) -> str:
    """Why a lost-round void is disproved, or "" (B-LOST-3). A relay that ended the game because it "could not read"
    round R is wrong when the record carries R's signature, or when a player handed the relay a verified signature of
    R or of a later round, which the signed log keeps as a round proof (`leavers.ROUND_PROOF`, B-LOST-4: the chain was
    being read while the relay claimed it was out of reach). A signature counts only when it verifies
    against the chain's pinned key; the relay cannot make one."""
    from emporia import beacon
    from emporia.game_kit import leavers
    log = leavers.with_side_acts(session, log)       # a round proof kept beside the chain counts as one in it
    data = _data(session)
    lost_rounds = lost_rounds_declared(session, published)
    held: list[tuple[str, int, str]] = []        # (where it came from, round, signature)
    for lost in lost_rounds:
        try:
            mine = rand_game.stored_sig(data, lost)
            if not mine and getattr(module, "creation_round", None) and module.creation_round(data) == lost:
                mine = rand_game.sig_bytes(data)
        except (ValueError, TypeError, AttributeError):
            mine = b""          # a signature that is not hex is no proof (the record's own check says so)
        if mine:
            held.append(("the record", lost, mine.hex()))
    from emporia.game_kit import leavers
    for e in leavers.round_proof_entries(log):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        if isinstance(pl.get("round"), int) and isinstance(pl.get("beacon_signature"), str):
            held.append((f"a round proof of {pl.get('agent_id') or 'a player'} in the signed log", pl["round"],
                         pl["beacon_signature"]))
    held = list(dict.fromkeys(held))        # one check of a signature, however often the log repeats it
    checked = 0
    for lost in lost_rounds:
        for where, rnd, sig in held:
            if (where == "the record" and rnd != lost) or (where != "the record" and rnd < lost):
                continue
            checked += 1
            if checked > MAX_PROOFS_CHECKED:
                # each check is a third of a second of pairing: a log stuffed with them must not stall a verifier, and
                # no honest relay keeps this many for one table
                return (f"the relay ended this game as a void because it could not read drand round {lost}, and its "
                        f"record carries more than {MAX_PROOFS_CHECKED} round signatures to check against that, more "
                        "than a relay keeps for one table: it is not read as an honest void")
            if beacon.verify(rnd, sig):
                what = f"drand round {rnd}" if rnd == lost else f"drand round {rnd}, newer than round {lost},"
                return (f"the relay ended this game as a void because it could not read drand round {lost}, and "
                        f"{where} carries {what} with its true signature: the round was not out of reach")
    return ""


def _record_status(module: Any, session: dict[str, Any], keys: dict[str, str] | None,
                   published: dict[str, Any] | None, log: list[dict[str, Any]] | None) -> tuple[str, str] | None:
    if getattr(module, "USES_RAND", False):
        return _committed(module, session, keys, published, log)
    if module.creation_round(_data(session)) is not None:
        return _created(module, session, published, keys, log)
    return None


def signed_commitments(session: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, str], tuple[str, str] | None]:
    """`(by_player, alias, problem)`: the commitments the players signed (`config.rand.commits`, where the relay
    keeps them as signed), each under its player's current name, found by the player's stable id (a player renamed
    since is under another name than the one it committed under). `alias` maps the name a commitment sits under to
    its player. A commitment with no stable id is matched by name. `problem` is a `(status, why)` to answer at once:
    a FAIL for a commitment that is not its player's or a seat with none, "unchecked" for a seat whose commitment is
    not under its name and whose stable id the record does not give (nothing says whose it is)."""
    players = list(session.get("participants") or [])
    signed = ((session.get("config") or {}).get("rand") or {}).get("commits")
    signed = signed if isinstance(signed, dict) else {}
    joins = (session.get("creation") or {}).get("joins") or {}
    owner: dict[str, str] = {}
    for name, c in signed.items():
        stable = str(c.get("stable_id") or "") if isinstance(c, dict) else ""
        if stable and owner.setdefault(stable, name) != name:
            return {}, {}, (FAIL, f"{owner[stable]} and {name} hold commitments signed under one identity")
    by_player: dict[str, dict[str, Any]] = {}
    alias: dict[str, str] = {}
    for seat, p in enumerate(players):
        stable = str(((joins.get(p) or {}).get("stable_id")) or ((signed.get(p) or {}).get("stable_id")) or "")
        named = signed.get(p)
        if stable and stable in owner:
            name = owner[stable]
        elif isinstance(named, dict) and stable and named.get("stable_id") and named["stable_id"] != stable:
            return {}, {}, (FAIL, f"the commitment under {p}'s name is signed by another identity than {p}'s")
        elif isinstance(named, dict):
            name = p
        elif stable:
            return {}, {}, (FAIL, f"{p} has no commitment for seat {seat}")
        else:
            return {}, {}, (UNCHECKED, f"{p} has no commitment under its name, and the record gives no stable id "
                                       "to find it by (a player renamed since?): whose commitment it is, is not shown")
        if name in alias:
            return {}, {}, (FAIL, f"{alias[name]} and {p} are seated on one commitment")
        alias[name] = p
        by_player[p] = signed[name]
    if extra := sorted(set(signed) - set(alias), key=str):
        return {}, {}, (FAIL, f"the record holds a commitment from {', '.join(map(str, extra))}, who did not play "
                              "this game: the commitments must be exactly the seated players'")
    return by_player, alias, None


def configured_seats(module: Any, session: dict[str, Any]) -> int:
    """How many seats the game's settings say it waits for (`module.seats(config)`), 0 for a game that names none or
    settings the module cannot read: a played game with fewer players than that had a seat taken out of its record."""
    try:
        return int(module.seats(session.get("config") or {}))
    except Exception:  # noqa: BLE001
        return 0


def _committed(module: Any, session: dict[str, Any], keys: dict[str, str] | None,
               published: dict[str, Any] | None, log: list[dict[str, Any]] | None = None) -> tuple[str, str]:
    """`emporia:rand:v1`: the draws were what nobody could choose, and the published result follows."""
    from emporia import beacon, rand, wire
    from emporia.game_kit import leavers
    identity = signatures()
    players = list(session.get("participants") or [])
    data = _data(session)
    r = data.get("rand") or {}
    sid = session["session_id"]
    if session.get("status") not in ("completed", "abandoned"):
        return UNCHECKED, "the game is not over, so its secrets are not revealed yet"
    if len(players) < max(module.MIN_PARTICIPANTS, configured_seats(module, session)):
        if moves_recorded(data):
            return FAIL, "moves are recorded for a game with fewer players than it needs: a player was left out"
        return UNCHECKED, "the game ended before it started, so nothing was drawn"
    commits, alias, early = signed_commitments(session)
    if early:
        return early
    if r.get("commits") != ((session.get("config") or {}).get("rand") or {}).get("commits"):
        return FAIL, ("the commitments the game's state holds are not the ones its players signed: every seat a draw "
                      "is computed for must be the signed one, so the state's copy is not read")
    unsigned_set: list[str] = []
    for seat, p in enumerate(players):
        c = commits[p]
        if c.get("seat") != seat:
            return FAIL, f"{p} has no commitment for seat {seat}"
        at_key = ""
        if keys is not None:
            key = keys.get(p)
            if not key:
                return UNCHECKED, f"no public key for {p} to check its commitment"
            signed = wire.signed_rand_commit_payload(sid, c.get("stable_id", ""), seat, c["hash"], c["beacon_round"],
                                                     c["at"])
            at_key = identity.signing_key_for(key, c.get("at")) if c.get("at") else key
            if not (at_key and identity.verify(signed, c.get("signature", ""), at_key)):
                return FAIL, f"{p}'s commitment is not its own signature"
        if why := rand.commit_round_problem(c["at"], c["beacon_round"]):
            return FAIL, f"{p}'s commitment: {why}"
        if "seen" not in c:
            unsigned_set.append(p)          # a client that sent no signed set, or a field left out: never ok
        elif keys is not None and not identity.verify(   # the commitments it signed as already in
                wire.signed_rand_seen_payload(sid, c.get("stable_id", ""), seat, c["hash"], c["seen"]),
                c.get("seen_signature", ""), at_key):
            return FAIL, f"{p}'s signed set of earlier commitments is not its own signature"
    for seat, p in enumerate(players):      # the closed set: what each player signed is what sits before its seat
        if "seen" in commits[p] and commits[p]["seen"] != rand.seen_hash((commits[q] for q in players), seat):
            return FAIL, (f"{p} (seat {seat}) signed a different set of earlier commitments than the record holds "
                          f"before its seat. The statement is {p}'s own, under its key: either {p} signed a set that "
                          f"was not the table's, or a commitment was put in, taken out or changed ahead of seat "
                          f"{seat} after {p} joined. The record does not say which, so this draw cannot be shown to "
                          "be one nobody chose")
    # a game that keeps a seat order (Liar's dice draws its turn order from it) keeps the signed seats, in order: a seat
    # moved, added or taken out there changes whose turn it was, and no stored move would show it
    if "seats" in data and [alias.get(str(p), str(p)) for p in data["seats"] or []] != players:
        return FAIL, ("the seat order the game's state holds is not the players' signed seats: the turn order is "
                      "drawn from it, so whose turn it was is not the one the players signed")
    rnd = max(int(commits[p]["beacon_round"]) for p in players)
    if r.get("round") != rnd or r.get("scope") != sid:
        return FAIL, "the game's round or scope is not the one its commitments name"
    # B-COMMIT-6: each seat's own word that it saw this closed set before the round could be known
    played = moves_recorded(data) or any(isinstance(e, dict) and not e.get("genesis") and not leavers.not_a_move(e)
                                          for e in log or [])
    confirmed = rand_confirm.record_problem(session, players, commits, alias, keys, log, played)
    if confirmed and confirmed[0] == FAIL:
        return confirmed
    reveals = {}
    for p, rev in (r.get("reveals") or {}).items():
        if alias.get(p, p) not in commits:
            return FAIL, f"the record holds a revealed secret from {p}, who did not play this game"
        reveals[alias.get(p, p)] = rev
    # what every check below reads: the signed commitments, each under its player's name (never the state's copy)
    moved = {old: p for old, p in alias.items() if old != p}       # players renamed since they committed
    checked = renamed({**data, "rand": {**r, "commits": commits, "reveals": reveals}}, moved)
    sig = r.get("beacon_sig")
    if (sig or r.get("beacons")) and not beacon.bls_available():
        return UNCHECKED, beacon.BLS_MISSING             # not a forged signature: the check cannot run
    if len(r.get("beacons") or {}) > MAX_STORED_BEACONS:
        return FAIL, (f"the record stores {len(r['beacons'])} beacons, more than any game draws from "
                      f"({MAX_STORED_BEACONS}): it is not checked signature by signature")
    for b_round, b_sig in (r.get("beacons") or {}).items():       # a draw per turn: every round it used
        if not str(b_round).isdigit() or int(b_round) < 1:
            return FAIL, f"the stored beacons name {b_round!r}, which is not a drand round"
        if int(b_round) == rnd and b_sig == sig:
            continue                                              # the game's own round: checked just below
        if not drand_signed(b_round, b_sig):
            return FAIL, f"the stored beacon for round {b_round} is not drand's signature (pinned key)"
    if not sig:
        if lost_round_end_declared(session, published):
            if void_agreed_by_all(session, keys, log, published):
                return OK, ("the game ended as a void for a round nobody could read, and every seat signed that void "
                            "(no hands were drawn)")
            return UNCHECKED, ("the relay ended the game as a void for a round it could not read: no hands were drawn, "
                               "and that the round was out of its reach is the relay's word")
        if moves_recorded(data):
            return FAIL, ("moves or bids are recorded and the record holds no signature of the game's round: nothing "
                          "could have been dealt, so the record is not one a play produced")
        return UNCHECKED, "the game ended before its beacon round was needed: no hands were drawn"
    if not drand_signed(rnd, sig):
        return FAIL, f"the stored beacon for round {rnd} is not drand's signature (pinned key)"
    if why := turn_window_problem(module, data):
        return FAIL, why
    for p, rev in reveals.items():
        if not hasattr(module, "reveal_problem"):
            return UNCHECKED, "this game's module has no check of a revealed secret"
        if why := module.reveal_problem(commits[p], rev):
            return FAIL, f"{p}'s reveal: {why}"
    ruled = rand_game.ruled(checked, (session.get("state") or {}).get("metadata"))
    if why := _drawn_problem(module, ruled, players, renamed(published, moved),
                             {**session, "outcome": renamed(session.get("outcome"), moved)}):
        return FAIL, why
    if why := step_problem(log):             # a move taken out of the log, with the state, stays in the chain
        return FAIL, why
    tied = stored_moves(module, session, log)
    if tied is not None and tied[0]:
        return FAIL, tied[0]
    revealed = len(reveals)
    said = []
    witnessed = _witnessed(module, session, keys, log, data, said)        # B-WITNESS-1 to 7
    if witnessed is not None:
        return witnessed
    if tied is not None and (why := unbound_moves(module, session, log)):
        said.append(why)
    if keys is None:
        said.append("the commitments' signatures were not checked (no keys): they are the relay's word")
    if confirmed:
        said.append(confirmed[1])
    if unsigned_set:
        said.append(f"{', '.join(unsigned_set)} signed no set of earlier commitments (a client that sent none, or "
                    "the field was left out), so the closed set is not shown")
    if tied is None and log is None and hasattr(module, "stored_moves_problem") and moves_recorded(data):
        said.append("the stored moves were not compared with the signed log (none given)")
    if said:
        return UNCHECKED, (f"round {rnd} is drand's, {revealed} revealed secret(s) recompute to what was published; "
                           + "; ".join(said))
    return OK, (f"commitments are the players' own, round {rnd} is drand's, {revealed} revealed secret(s) recompute "
                "to what was published")


def _witnessed(module: Any, session: dict[str, Any], keys: dict[str, str] | None, log: list[dict[str, Any]] | None,
               data: dict[str, Any], said: list[str]) -> tuple[str, str] | None:
    """The witness reading of a drawing game's record, one place for every game that draws (`_committed`, `_created`):
    the log's moves must be its players' own signatures (`unsigned_move`: what a witness says is its signer's), then
    `witness_finding` reads every act. A FAIL is returned; anything the record cannot show is added to `said` (the
    verdict is then at most "unverified"); None when nothing failed."""
    if log is None:
        if moves_recorded(data):
            said.append("the acts' witnesses were not read (no signed log): when and in what order each act was taken "
                        "rests on the relay")
        return None
    if keys is None:
        return None            # the caller says the signatures were not checked
    signed = unsigned_move(session, log, keys)
    if signed[0] == FAIL:
        return FAIL, signed[1]
    if signed[0] == UNCHECKED:
        said.append(signed[1])
        return None
    found = witness_finding(module, session, log)
    if found is not None and found[0] == FAIL:
        return FAIL, found[1]
    if late := due_rounds.late_problem(module, session, log):       # an act after its own due round (B-DUE-2)
        return FAIL, late
    if held := due_rounds.held_problem(module, session, log):       # in time only by a hold the relay states: its word
        said.append(held)
    if found is not None and found[0] == UNCHECKED:
        said.append(found[1])
    return None


def _created(module: Any, session: dict[str, Any], published: dict[str, Any] | None,
             keys: dict[str, str] | None = None, log: list[dict[str, Any]] | None = None) -> tuple[str, str]:
    """A public draw from a round named at the game's creation, with no commitments (dealt Blotto's field weights;
    `module.creation_round`): the round is the one the game was created with and was named ahead of the creator's
    signed time, the scope is the game's id, the stored signature is drand's (BLS, pinned key), and what the game
    stored of the draw is what that signature gives."""
    from emporia import beacon, rand
    data = _data(session)
    rnd = module.creation_round(data)
    sid = session["session_id"]
    players = list(session.get("participants") or [])
    r = data.get("rand") or {}
    try:
        named = module.creation_round(module.initial_state(players, session.get("config") or {}).data)
    except Exception:  # noqa: BLE001 - a config the module cannot start from is a record that cannot be checked
        named = None
    if named != rnd:
        return FAIL, f"the state draws from drand round {rnd}, and the game was created naming {named}"
    if r.get("scope") != sid:
        return FAIL, "the scope of the game's draw is not the game's id"
    sig = r.get("beacon_sig")
    if not sig:
        if why := _drawn_problem(module, data, players, published, session):
            return FAIL, why
        if moves_recorded(data) and not lost_round_end_declared(session, published):
            return FAIL, (f"moves are recorded and the record holds no signature of drand round {rnd}: the game's "
                          "weights could not have been dealt")
        if lost_round_end_declared(session, published) and void_agreed_by_all(session, keys, log, published):
            return OK, (f"the game ended as a void for drand round {rnd}, which nobody could read, and every seat "
                        "signed that void (nothing was drawn)")
        return UNCHECKED, f"the game ended before drand round {rnd} was needed: nothing was drawn"
    if not beacon.bls_available():
        return UNCHECKED, beacon.BLS_MISSING             # not a forged signature: the check cannot run
    if not drand_signed(rnd, sig):
        return FAIL, f"the stored beacon for round {rnd} is not drand's signature (pinned key)"
    if why := _drawn_problem(module, data, players, published, session):
        return FAIL, why
    _, at = _creator(session)
    if at and (why := rand.commit_round_problem(at, rnd)):
        return FAIL, f"the round named at creation: {why}"
    said: list[str] = []
    if not at:
        said.append("the record carries no signed creation time, so it is not shown that the round was named ahead")
    witnessed = _witnessed(module, session, keys, log, data, said)        # B-WITNESS-1 to 7
    if witnessed is not None:
        return witnessed
    if keys is None and log is not None:
        said.append("the moves' signatures were not checked (no keys), so the acts' witnesses were not read")
    if said:
        return UNCHECKED, f"round {rnd} is drand's and the draw is what it gives; " + "; ".join(said)
    return OK, f"round {rnd} was named ahead at creation, is drand's, and the draw the game used is what it gives"


def replay_start(module: Any, session: dict[str, Any]) -> SessionState | None:
    """The state a replay of the signed log starts from. A game replayed on its stored beacons (`REPLAY_WITH_RAND`):
    `module.replay_state` (None when it has none). Any other game: `initial_state`, with the signature of a round
    named at its creation when the final state drew from it, as the relay had it before the first move."""
    if getattr(module, "REPLAY_WITH_RAND", False):
        return module.replay_state(session)
    state = module.initial_state(list(session["participants"]), session.get("config") or {})
    final = _data(session)
    drawn, sig = module.creation_round(final), (final.get("rand") or {}).get("beacon_sig")
    if drawn is not None and sig and module.creation_round(state.data) == drawn:
        state = module.with_beacon(state, drawn, sig)
    return state
