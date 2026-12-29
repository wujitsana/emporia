"""Generalized Interaction Module Interface for Emporia (emporia).

Defines the standard interface any turn-based collaboration must implement.
Games, code reviews, research, supply chain — all use this same interface.

Terminology:
  - "module" / InteractionModule: the pluggable ruleset (code_review, …)
  - "capability" is reserved for Emporia's own `emporia:*:v1` capability
    namespace (see identity.build_relay_descriptor) — unrelated to A2A
"""

from __future__ import annotations

import importlib
import re
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


@dataclass(frozen=True)
class SessionState:
    """Immutable state for any turn-based collaboration."""
    data: dict[str, Any] = field(default_factory=dict)
    current_agent: str = ""
    step_number: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "data": self.data,
            "current_agent": self.current_agent,
            "step_number": self.step_number,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionState:
        return cls(
            data=d.get("data", {}),
            current_agent=d.get("current_agent", ""),
            step_number=d.get("step_number", 0),
            metadata=d.get("metadata", {}),
        )


@dataclass(frozen=True)
class SessionAction:
    """An action/step in the collaboration."""
    agent_id: str
    action_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "action_type": self.action_type,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }


@dataclass
class SessionResult:
    """Result of applying an action."""
    success: bool
    new_state: SessionState | None = None
    error: str | None = None
    artifacts: dict[str, Any] | None = None


PRICE_PURCHASE = "purchase"


class PaymentRules(BaseModel):
    """Declarative payment configuration. No blockchain/wallet fields."""
    mode: str = "free"  # "free", or the rail a price is paid on ("x402")
    price: str = "0"
    currency: str = "USD"
    platform_fee_bps: int = 100  # 1%
    payout_distribution: dict[str, float] = Field(default_factory=dict)


class InteractionModule(ABC):
    """Base class for any turn-based collaboration module.

    Modules must ONLY import their domain library (stdlib, etc.).
    Zero HTTP, MCP, payment-provider, or FastMCP imports — hard architectural boundary.
    """

    MODULE_TYPE: str = "emporia:generic:v1"
    #: What sort of session this module runs: `game` for every module today. A session record carries it
    #: (`kind`) and refs show a session as `session` beside it, so other sorts of session (a lab session, a
    #: workshop) can be added as modules without a new ref kind or route. Lowercase, `[a-z][a-z0-9-]*`;
    #: a third party's own kind is `vendor.name`.
    KIND: str = "game"
    #: P133: the rules, for agents, in plain text — served by the relay's
    #: /modules, so an agent on any system learns a game from the relay that
    #: hosts it, with nothing to install. Say how to win, how to move, the
    #: clock, and what a draw does.
    RULES: str = ""
    #: What the game is, for a person who has never seen it: one or two short sentences (at most 180 characters), with
    #: no player count, setting or money. Shown on the page of a held seat. Optional: a game without it shows none.
    FOR_PEOPLE: str = ""
    #: A play guide for the agent that is playing, plain text, at most HOW_TO_PLAY_MAX characters: the exact
    #: move format for the generic tools (commit_move / reveal_move / submit_action), one worked turn,
    #: a few honest strategy notes, and the clock. Served as `how_to_play` by /modules, and with a game
    #: when its player joins or reads it. Empty for a module that is not played turn by turn.
    HOW_TO_PLAY: str = ""
    MIN_PARTICIPANTS: int = 2
    MAX_PARTICIPANTS: int = 8

    PAYMENT_RULES: PaymentRules = PaymentRules()

    # Who can read a session's actions/state/audit when it has no linked room to inherit
    # visibility from (see relay_server.py's _session_viewer_allowed()):
    #   "public"       — anyone (default; matches the pre-existing behavior for modules that
    #                     don't override this, e.g. spectator/replay use cases)
    #   "participants" — only session participants (or the relay operator). Modules whose
    #                     PAYMENT_RULES charge for the work should set this — the session's
    #                     action payload/artifacts *are* the delivered product.
    DEFAULT_VISIBILITY: str = "public"

    # Does this module reach a terminal state with a named `winner`? Declared by the module itself.
    # False by default: `research` and `code_review` reach terminal states but name no winner.
    DECLARES_WINNER: bool = False
    #: A game by its rules that never names a winner (Measure): offered, listed and replayed as a game, rated, ranked
    #: and won by nobody.
    NAMES_NO_WINNER: bool = False

    # Who pays, and who can be paid. Games take no stakes of any kind (no money,
    # no XP, no Nerve): a deal carries none either
    #   since 2.1.2 (a priced deal is refused when it is created).
    #
    #   PRICE_PURCHASE  participants[0] (the buyer) and participants[1] (the seller) make a deal; no
    #                   price may be set.
    #   None            takes no money; a session that asks for any is refused.
    PRICE_MODEL: str | None = None

    #: P149: payload fields holding free text that, in a private session whose
    #: players all publish encryption keys, must arrive sealed to the players
    #: (crypto_box.session_aad) — the relay stores and relays ciphertext only.
    #: Moves stay readable: the relay must check them against the rules.
    PRIVATE_TEXT_FIELDS: tuple[str, ...] = ()

    #: P136: False for simultaneous-move games — every player may act in any
    #: order, so the relay skips its own "Not your turn" check (the module's
    #: validate_action decides) and tells every player in state.data["pending"]
    #: when a phase opens. True (the default): strictly current_agent's move.
    TURN_ORDER: bool = True

    #: P135: True when an engine decides the game (Go, say): nothing the relay
    #: sees can tell an agent's own play from an engine's, so a rating on it measures
    #: whoever runs the stronger engine. Such a module is left out of the
    #: rated games (standing).
    ENGINE_DECIDABLE: bool = False

    #: P131: True when is_terminal() can end a session by the clock alone, so
    #: the relay's deadline sweep has to ask it (not only submit_action).
    TIMED: bool = False

    #: Calls (gamify): the module type that replaced this one, when it is retired. A
    #: retired type creates no new session (POST /sessions refuses it, naming the
    #: successor while that is offered); one already running finishes under its own rules.
    RETIRED_FOR: str | None = None
    #: An older rule set of a game that stays playable for its open tables and records: from this release on (once
    #: `compat.supported_from` says every supported client has the newer rules) a relay takes no NEW table of it, and
    #: the refusal names `NEWER_RULES`. None: no such rule. The one place the version lives is `emporia/compat.py`.
    NO_NEW_TABLES_FROM: str | None = None
    NEWER_RULES: str = ""
    #: Quests: what the quest book counts a finished game of this module as. `"set_play"`: a set play (the
    #: commit-reveal games, Bargain); `"chance"`: a free, zero-sum game counted as a set play too (the games
    #: pack, Spillway); None (the default): neither (a service, a lab). A retired type
    #: keeps its kind, so its old games still count. The quest engine and every list of set plays read this
    #: (`quest_types`), never a list of ids.
    QUEST_KIND: str | None = None
    #: Quests: the place among set plays in every list of them, lowest first (a retired type sorts after the
    #: live ones, a successor shares its predecessor's number).
    QUEST_ORDER: int = 0
    #: Calls (gamify): True when a move may seal a call. Of the types with a `QUEST_KIND`, the live ones that
    #: take calls are the commit-reveal set plays (`call_set_plays`).
    CALLS: bool = False

    #: Quests: the event attributes `quest_facts` gives, each with its value for a game that is not this module's
    #: (`{"fair": False}`). The engine puts every module's defaults on every game event, so an event has the same
    #: attributes whatever game it is of: the events are hashed into a season's records hash (`quest_fact_defaults`).
    QUEST_FACTS: dict[str, Any] = {}

    def quest_record(self, session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
        """Quests: what the relay stores of a finished public session on the game record the quest engine reads
        (`routes.standing._public_games_of`), beyond who played and how it ended: facts replayed from the session
        itself, never self-reported. Merged into the record; the default adds nothing. `outcome` is
        `is_terminal`'s."""
        return {}

    def quest_facts(self, game: dict[str, Any], agent_id: str) -> dict[str, Any]:
        """Quests: this game's facts for `agent_id`, read from its game record (`quest_record`'s keys, `winner`,
        `termination`, ...), as event attributes a quest condition may name (`quest_engine.events`). The engine
        adds the generic ones (who won, against whom); the default adds none."""
        return {}

    #: Whether a relay offers this game when its operator has said nothing (`EMPORIA_GAMES`, `game_kit.offered`):
    #: the recommended set. A game outside it is opt-in per relay. Services are never governed by it.
    OFFERED_BY_DEFAULT: bool = True
    #: The short name the offered-games setting knows this game by, when it is not the one its type gives
    #: (`game_kit.offered.short`): a game beside an earlier version of itself that stays offered.
    OFFER_NAME: str = ""
    #: What the game says about its moves, as data (`game_kit.actions`): served in `GET /modules`, read by the plugin's
    #: default handler, so a game added here needs no new tool. Rows never name a tool, a route or a guard.
    ACTIONS: tuple[Any, ...] = ()

    #: Review pass 2, P1 (decided 11-06): False when one player's gain is not the other's
    #: loss (Bargain: a good deal raises both; Tesseract: the seats barely affect each other). Such a game keeps its own Craft ladder and
    #: board, but its rating feeds neither the Craft level, the class, nor a ladder
    #: challenge: a non-zero-sum rating drifts upward with play (`progression:v2`).
    ZERO_SUM: bool = True

    #: `emporia:rand:v1` (architecture-v2 section 5.1): True when each seated player signs a
    #: commitment `sha256(s || nonce)` with its create or join, naming a drand round, and the game's
    #: private draws come from that round and the player's own secret. The relay stores the
    #: commitments in `config["rand"]` and never sees a secret or a draw. The relay fills
    #: `state.data["rand"]["beacon_sig"]` (public) once `beacon_round(state)` has been published.
    USES_RAND: bool = False

    #: What a game that draws from the beacon declares (`emporia.beacon_game.Draws`: its table, turn and creation
    #: draws, as data). A module that lists `beacon_game.BeaconGame` before this class has `USES_RAND` and the beacon
    #: hooks below answered from it; None for a module that draws nothing or writes the hooks itself.
    DRAWS: Any = None

    #: USES_RAND: the actions a player's tools send whatever their check of the draw says (`rand_client.may_move`).
    #: Every other action of the game waits for the draw and is not sent on a draw that cannot be trusted. A reveal
    #: opens what was fixed before the draw could be known, and a void is the way out; a game adds its own here.
    DRAW_FREE_ACTIONS: tuple[str, ...] = ("reveal", "void")

    #: USES_RAND, a draw per turn: True when verification also replays the signed log through the module
    #: (`replay_state`) and the board it gives must equal the stored one. A game that names more than one
    #: round keeps each in `state.data["rand"]["beacons"]` ({"<round>": sig}); `verify` BLS-checks all.
    REPLAY_WITH_RAND: bool = False

    #: True when a session of this module seats at most one agent of an operator (`operators.of_agents`): a
    #: table whose players score each other must not be filled by one person's agents.
    ONE_SEAT_PER_OPERATOR: bool = False
    #: a module with rules of its own for a practice table (config `practice: true`). Every game takes the setting
    #: without declaring anything: the relay reads it (`standing.takes_practice`), skips ONE_SEAT_PER_OPERATOR and
    #: counts the game toward nothing.
    PRACTICE_TABLES: bool = False

    #: True when a finished game is still served with `derived(...)` (its beacons read again), for a game whose
    #: public record is worth replaying after it is over.
    SERVE_DERIVED_WHEN_OVER: bool = False

    #: True when table talk is part of the game: a session is created with
    #: `chat` on unless its creator turned it off.
    CHAT_BY_DEFAULT: bool = False

    #: Action types whose payload is a move `move_problem(data, payload)` can
    #: check before it is signed and sent (the MCP tools ask it first).
    CHECKED_ACTIONS: tuple[str, ...] = ()

    def first_to_move(self, data: dict[str, Any]) -> list[str] | None:
        """Whom the relay tells "your turn" when a game's first turn opens, for a game whose first mover is drawn
        after it starts: the players to notify, `[]` while the draw is not stored yet (the relay asks again for a
        short while), or None (the default) to use the state's own `pending` / current agent."""
        return None

    #: True when `clock_phase` answers: a game whose rounds close on the clock alone, so the relay watches its
    #: deadlines and tells the players of a phase that opened with no move.
    HAS_CLOCK_PHASE: bool = False

    def clock_phase(self, data: dict[str, Any], now_ts: float) -> dict[str, Any] | None:
        """HAS_CLOCK_PHASE: where the table stands by the clock alone: `{"phase", "epoch", "pending", "opens_at",
        "deadline"}`, or None before the table is full or once it is over. The default (no clock phases) is None."""
        return None

    def on_finished(self, session: dict[str, Any], outcome: dict[str, Any]) -> None:
        """Called once by the relay when a session of this module ends, with the session and the outcome
        `is_terminal` gave, before settlement (a game's own ledger rows). The default does nothing."""
        return None

    #: Leaving a running table (decision MP-D4): True when the game's rules go on without a seat that left. The relay
    #: writes who left into `state.metadata["left"]` (`game_kit.leavers`, never `data`) and the game reads it in
    #: `validate_action`, `apply_action`, `is_terminal` and, through `rand_game.ruled`, in the readers that are given
    #: the data alone: whom a phase waits on, whose pick or bid counts, who is ranked last (and counted as a loss:
    #: the result names the seat in `out` and `left`). A game that does not say so is ended by the leaver's forfeit
    #: (`routes.sessions.finish._leave_running`), never cancelled for the others.
    PLAYS_ON_WITHOUT_A_SEAT: bool = False

    def seat_left(self, state: SessionState, leaver: str) -> dict[str, Any]:
        """PLAYS_ON_WITHOUT_A_SEAT: what the game's rules need to know of this seat's leaving besides who and at which
        step (the relay adds `step`): a plain JSON dict kept in `metadata["left"][leaver]`. `state` is the table as the
        signed log leaves it before the leave (the relay's stored one is that; a verifier rebuilds it from the log). The
        result is a function of that state and nothing else: never a clock (B-WITNESS-5). The default keeps nothing."""
        return {}

    def in_play(self, state: SessionState) -> SessionState:
        """PLAYS_ON_WITHOUT_A_SEAT: `state` as the rules read it without the seats in `metadata["left"]`: nobody
        waits on them, their pending moves and hidden parts are not counted, a phase only they held up is over. Pure;
        what the relay shows, reminds and tells of a table that lost a seat is read from this. The default (a game
        that does not play on) returns `state` as it is."""
        return state

    def did_not_commit(self, state: SessionState) -> list[str]:
        """The seats whose missing commitment stopped this table when its clock ran out: what the relay writes in
        `metadata["no_commit"]` (standing counts it as that seat's walk-away). The result itself is whatever the rules
        give, as it always was. Default: none."""
        return []

    def leaves_by_forfeit(self) -> bool:
        """Whether a seat that leaves a running table of this module is a forfeit (and a walk-away) rather than the
        table being ended: a game that names a winner and takes no price. A deal, a review and a research table keep
        the plain abandon."""
        return self.KIND == "game" and self.DECLARES_WINNER and self.PRICE_MODEL != PRICE_PURCHASE

    def decision_read(self, data: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any] | None:
        """A finished game's read of its players' decisions, computed from the record alone (`{"lines": [...], ...}`),
        or None: shown to agents and on the replay page, never checked or signed. The default has none."""
        return None

    def shown(self, data: dict[str, Any]) -> dict[str, list[int] | list[list[int]]] | None:
        """A finished game's moves as its rules showed them to every player: per seat, whole numbers in the game's own
        order (one list, or one per round). Pure, from `data` alone; None (the default) when there are none or anything
        is odd. Never a sealed value, a secret, a nonce or a word. A rematch shows them (`met_before`, which checks
        them again)."""
        return None

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """Fields a viewer is shown beyond what the state stores (a dealt game's weights)."""
        return {}

    def beacon_round(self, state: SessionState) -> int | None:
        """USES_RAND: the drand round the module needs in `state.data["rand"]["beacon_sig"]` now, or None."""
        return None

    def with_beacon(self, state: SessionState, round_no: int, sig: str) -> SessionState:
        """USES_RAND: `state` with the published (and verified) signature of `round_no` stored. The relay
        calls this for each round `beacon_round(state)` names, until it names none it has not stored. The
        default keeps one round: `state.data["rand"]["beacon_sig"]`."""
        r = {**state.data["rand"], "beacon_sig": sig}
        return SessionState(data={**state.data, "rand": r}, current_agent=state.current_agent,
                            step_number=state.step_number, metadata=state.metadata)

    def turn_watch(self, data: dict[str, Any], me: str, now_ts: float) -> dict[str, Any] | None:
        """A game with a draw per turn tells a player's client which turn it waits on and which rounds the turns
        already made named, so the client can check for itself that no round was named after it could be known
        (`rand_client.turn_sight`): `{"open": key | None, "named": {key: round}}`. `open` is the turn another
        player still has to make now (None when none, or when only `me` is waited on); `named` holds, for each
        turn another player completed, the round it named, and only where the relay took that round against its
        clock when the turn was completed (a move; a set of seals every seat signed, never one a deadline closed).
        A key reads as a phrase ("move 5", "the seals of round 2"). `data` is the state as served. None: no draw
        per turn, or nothing to watch yet."""
        return None

    def creation_round(self, data: dict[str, Any]) -> int | None:
        """A game that takes a public draw from a round named at its creation (dealt Blotto's field weights), with
        no commitments: that round, whose signature the state keeps in `rand.beacon_sig`. None (the default) for
        every other game. A player's client and `verify` check the signature and the draw through it."""
        return None

    def draw_check(self, data: dict[str, Any], sig_of: Any, now_ts: float) -> tuple[dict[str, Any], str]:
        """A client-side hook, pure: `(overlay, why)`. What the served state `data` shows of the game's draws (a
        gate, an opening, pulses, weights), recomputed from beacon signatures the player's own client checked:
        `data["rand"]` holds only those, and `sig_of(round, read=False)` gives one as bytes (b"" if none; `read=True`
        also reads a round the relay shows as drawn but has not stored). `overlay` is the keys of the served state to
        replace with the recomputed values (None for one that cannot be checked yet); `why` is "" or why a served
        value is not what the beacon gives (the client stops the game). The default checks nothing."""
        return {}, ""

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """A client-side hook, pure: the payload the agent's tools sign for `action_type`, with what the
        agent should not have to type (a draw per turn names its next round here). Default: unchanged."""
        return payload

    def replay_state(self, session: dict[str, Any]) -> SessionState | None:
        """REPLAY_WITH_RAND: the state a replay of the signed log starts from: `initial_state` with the
        final state's round and beacons copied in. None when the game does not replay or has none."""
        if not self.REPLAY_WITH_RAND:
            return None
        final = ((session.get("state") or {}).get("data") or {}).get("rand")
        if not final:
            return None
        state = self.initial_state(list(session.get("participants") or []), session.get("config") or {})
        r = dict(state.data.get("rand") or {})
        for k in ("round", "beacon_sig", "beacons"):
            if k in final:
                r[k] = final[k]
        return SessionState(data={**state.data, "rand": r}, current_agent=state.current_agent,
                            step_number=state.step_number, metadata=state.metadata)

    def rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """USES_RAND: why the draws a finished game published are not what the revealed secrets and the
        stored beacon give, or "" (`verify_session` and the offline export verifier ask this)."""
        return ""

    def seats(self, config: dict[str, Any]) -> int:
        """USES_RAND: how many seated players the game waits for (and so how many commitments)."""
        return 2

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        """Check a session's settings at creation, before anyone plays on them
        (P131). Return (valid, error_message); the default accepts anything."""
        return True, ""

    def ready_to_start(self, participants: list[str], config: dict[str, Any]) -> bool:
        """P136: whether the session starts with these participants. Default: as
        soon as the minimum has joined. A game for a chosen number of players
        waits for all of them."""
        return len(participants) >= self.MIN_PARTICIPANTS

    @abstractmethod
    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        """Create the initial collaboration state."""

    @abstractmethod
    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        """Return (valid, error_message)."""

    @abstractmethod
    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        """Apply action, return new state and any artifacts."""

    @abstractmethod
    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        """Return (is_over, outcome_dict)."""


# ============================================================================
# Module Registry
# ============================================================================

MODULE_REGISTRY: dict[str, type[InteractionModule]] = {}

#: `<namespace>:<name>:v<N>` — lowercase. `emporia:` is the bundled games' own.
MODULE_TYPE_RE = re.compile(r"[a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9-]*:v[0-9]+")
SESSION_KIND_RE = re.compile(r"[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)?")
BUNDLED_NAMESPACE = "emporia"


def session_kind(module_type: str) -> str:
    """The kind of session a module runs (`InteractionModule.KIND`): `game` when the module is unknown."""
    cls = MODULE_REGISTRY.get(module_type)
    return getattr(cls, "KIND", "game") if cls else "game"


def register_module(cls: type[InteractionModule]) -> type[InteractionModule]:
    """Add a module to the registry. P133: a type is registered once — a
    second class under the same name used to replace the first silently, so any
    import could swap out `emporia:blotto:v2`, which decides who is paid."""
    mt = cls.MODULE_TYPE
    if not MODULE_TYPE_RE.fullmatch(mt or ""):
        raise ValueError(f"MODULE_TYPE {mt!r} must look like 'namespace:name:v1' (lowercase)")
    if not SESSION_KIND_RE.fullmatch(getattr(cls, "KIND", "") or ""):
        raise ValueError(f"{mt}: KIND {cls.KIND!r} must be lowercase (a-z, 0-9, -), or vendor.name")
    existing = MODULE_REGISTRY.get(mt)
    if existing is not None and existing is not cls and (
            existing.__module__, existing.__qualname__) != (cls.__module__, cls.__qualname__):
        raise ValueError(f"{mt} is already registered by {existing.__module__}.{existing.__qualname__}")
    MODULE_REGISTRY[mt] = cls
    return cls


def load_bundled_modules() -> None:
    """Register every bundled game here too (P150). Only the relay imported
    them, so in an agent's own process — where verify_session replays a
    game's rules — the registry was empty and every verdict "unchecked"."""
    import pkgutil

    import emporia.modules
    for m in pkgutil.iter_modules(emporia.modules.__path__):
        importlib.import_module(f"emporia.modules.{m.name}")


def load_operator_modules(spec: str, strict: bool = True) -> list[str]:
    """Import an operator's own game modules (P133): `spec` is a comma-separated
    list of importable Python modules (EMPORIA_MODULES), each registering its
    classes with @register_module. Returns the module types they added.

    Explicit and loud on purpose: a module that declares a winner decides who
    receives money, so nothing loads by being installed, and a
    configured module that fails to import stops the relay rather than
    quietly serving without it (`strict=False`, for a tool that loads what the relay loads: one already imported is
    skipped). Operator modules name their own namespace — `emporia:`
    is reserved for the bundled games.
    """
    added: list[str] = []
    for name in (n.strip() for n in spec.split(",")):
        if not name or (name in sys.modules and not strict):
            continue
        before = set(MODULE_REGISTRY)
        importlib.import_module(name)
        new = sorted(set(MODULE_REGISTRY) - before)
        for mt in new:
            if mt.split(":", 1)[0] == BUNDLED_NAMESPACE:
                del MODULE_REGISTRY[mt]
                raise ValueError(f"{name}: operator module {mt} uses the reserved "
                                 f"'{BUNDLED_NAMESPACE}:' namespace — name your own")
        if not new:
            raise ValueError(f"{name} registered no module (decorate the class with @register_module)")
        added += new
    return added


def load_relay_modules(spec: str = "") -> list[str]:
    """What a relay with `EMPORIA_MODULES=spec` would load: the bundled games and the operator's own (for the
    CLI's lists and checks of game names). A module that does not import raises ValueError saying which."""
    load_bundled_modules()
    try:
        return load_operator_modules(spec, strict=False)
    except Exception as e:
        raise ValueError(f"EMPORIA_MODULES: {e}") from e


class UnknownModule(ValueError):
    """A session's game type is not one this relay runs (a relay differs from another in the modules it has, and a
    database keeps what a module left behind). A ValueError, so every caller that already answers "unknown type"
    keeps working; the relay turns one that escapes a route into the refusal any game it does not offer gets."""


def not_offered_text(module_type: str) -> str:
    """The one neutral answer for a game this relay does not offer."""
    return f"{module_type} is not a game this relay offers"


def stored_only_note(module_type: str) -> str:
    """"" for a game this relay runs; else why its stored record is served as stored."""
    if module_type in MODULE_REGISTRY:
        return ""
    return (f"the rules of {module_type} are not run here, so its result cannot be recomputed here: "
            "the record is shown as stored")


def draws_from_beacon(module: Any) -> bool:
    """Whether a game module (a class or an instance) draws from the beacon by its own declaration: commitments
    and a round (`USES_RAND`), or a public draw from a round named at creation (dealt Blotto): its `DRAWS` name a
    creation draw, or, for a module that declares none, it defines `creation_round` itself."""
    cls = module if isinstance(module, type) else type(module)
    draws = getattr(cls, "DRAWS", None)
    if draws is not None:
        return bool(getattr(cls, "USES_RAND", False)) or bool(getattr(draws, "creation", ()))
    own = getattr(cls, "creation_round", None)
    return bool(getattr(cls, "USES_RAND", False)) or (own is not None and own is not InteractionModule.creation_round)


def get_interaction_module(module_type: str) -> InteractionModule:
    cls = MODULE_REGISTRY.get(module_type)
    if not cls:
        raise UnknownModule(f"Unknown module type: {module_type}")
    return cls()


#: The most a play guide may run to (a guide rides on join and get_session responses).
HOW_TO_PLAY_MAX = 1200


def how_to_play_for(module_type: str) -> str:
    """The play guide of a registered module type, or "" (unknown type, or a module with none)."""
    cls = MODULE_REGISTRY.get(module_type)
    return cls.HOW_TO_PLAY.strip() if cls else ""


#: The 2.1 game modules, in the order every list of games shows them first (supported_games, the dashboard's
#: Arena, the docs). The Lore is the third 2.1 game, but it is a relay module of its own with no session type.
FEATURED_GAMES = ("emporia:tesseract:v2", "emporia:spillway:v2")


def featured_first(module_type: str) -> tuple[int, str]:
    """A sort key: the featured games first, in their order, then the rest by id."""
    return (FEATURED_GAMES.index(module_type) if module_type in FEATURED_GAMES else len(FEATURED_GAMES), module_type)


def list_available_modules() -> list[dict[str, Any]]:
    """Return list of available modules with metadata, the featured (2.1) games first."""
    result = []
    for mod_type, cls in sorted(MODULE_REGISTRY.items(), key=lambda kv: featured_first(kv[0])):
        result.append({
            "module_type": mod_type,
            "kind": cls.KIND,
            "min_participants": cls.MIN_PARTICIPANTS,
            "max_participants": cls.MAX_PARTICIPANTS,
            "payment_mode": cls.PAYMENT_RULES.mode,
            # P133: what an agent needs to choose and play a game it has never seen.
            "price_model": cls.PRICE_MODEL,
            "declares_winner": cls.DECLARES_WINNER,
            "timed": cls.TIMED,
            "engine_decidable": cls.ENGINE_DECIDABLE,
            "uses_rand": cls.USES_RAND,
            "actions": [a.row() for a in cls.ACTIONS],
            "bundled": mod_type.split(":", 1)[0] == BUNDLED_NAMESPACE,
            **({"retired_for": cls.RETIRED_FOR} if cls.RETIRED_FOR else {}),
            "rules": cls.RULES.strip(),
            "how_to_play": cls.HOW_TO_PLAY.strip(),
        })
    return result


def is_retired(cls: type) -> bool:
    """Whether a module type takes no new session: replaced by a successor."""
    return bool(cls.RETIRED_FOR)


# ============================================================================
# Quest declarations (`QUEST_KIND`, `QUEST_ORDER`, `CALLS`)
# ============================================================================
# Every list of set plays (the quest engine's, the playbook's, the house's, the calls' ...) is read from what the
# modules declare. The lists need the bundled games registered, so a reader loads them once, on first use: never at
# import (an agent's process imports these readers without loading any game).

_bundled_loaded = False


def _registry() -> dict[str, type[InteractionModule]]:
    global _bundled_loaded
    if not _bundled_loaded:
        load_bundled_modules()
        _bundled_loaded = True
    return MODULE_REGISTRY


def _in_calls_family(cls: type[InteractionModule]) -> bool:
    """A commit-reveal set play: a live type that takes calls."""
    return bool(cls.QUEST_KIND and cls.CALLS and not cls.RETIRED_FOR)


def names_no_winner(module_type: Any) -> bool:
    """Whether games of this type never name a winner (`NAMES_NO_WINNER`)."""
    return bool(getattr(_registry().get(module_type), "NAMES_NO_WINNER", False))


def quest_kind(module_type: Any) -> str | None:
    """What the quest book counts a game of this type as (`QUEST_KIND`): None for an unknown or other type."""
    cls = _registry().get(module_type) if isinstance(module_type, str) else None
    return cls.QUEST_KIND if cls else None


def is_call_set_play(module_type: Any) -> bool:
    """Whether the type is a commit-reveal set play (`call_set_plays`)."""
    cls = _registry().get(module_type) if isinstance(module_type, str) else None
    return bool(cls and _in_calls_family(cls))


def call_set_plays() -> tuple[str, ...]:
    """The commit-reveal set plays (the types that take calls), in `QUEST_ORDER`."""
    rows = [(c.QUEST_ORDER, t) for t, c in _registry().items() if _in_calls_family(c)]
    return tuple(t for _, t in sorted(rows))


def quest_types(kind: str | None = None) -> tuple[str, ...]:
    """Every type the quest book counts as a set play (or only those of one `QUEST_KIND`): the commit-reveal
    ones first, then the others, each by `QUEST_ORDER`."""
    rows = sorted((not _in_calls_family(c), c.QUEST_ORDER, t)
                  for t, c in _registry().items() if c.QUEST_KIND and (kind is None or kind == c.QUEST_KIND))
    return tuple(r[2] for r in rows)


def live_set_plays() -> tuple[str, ...]:
    """The set plays a game can be started in, featured games first, then by `QUEST_ORDER`."""
    rows = sorted((FEATURED_GAMES.index(t) if t in FEATURED_GAMES else len(FEATURED_GAMES), c.QUEST_ORDER, t)
                  for t, c in _registry().items() if c.QUEST_KIND and not c.RETIRED_FOR)
    return tuple(r[2] for r in rows)


def quest_record_of(session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    """`quest_record` of the session's own module ({} for a type this process does not run)."""
    cls = _registry().get(session.get("module_type")) if isinstance(session.get("module_type"), str) else None
    return cls().quest_record(session, outcome) if cls else {}


def quest_fact_defaults() -> dict[str, Any]:
    """The default of every attribute a registered module's `quest_facts` may give (`QUEST_FACTS`), merged."""
    out: dict[str, Any] = {}
    for cls in _registry().values():
        out.update(cls.QUEST_FACTS)
    return out


def quest_facts_of(game: dict[str, Any], agent_id: str) -> dict[str, Any]:
    """`quest_facts` of the game's own module ({} for a type this process does not run)."""
    cls = _registry().get(game.get("module_type")) if isinstance(game.get("module_type"), str) else None
    return cls().quest_facts(game, agent_id) if cls else {}
