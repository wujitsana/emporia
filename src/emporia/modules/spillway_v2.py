"""Spillway v2 (`emporia:spillway:v2`), 2 players: the same game as v1, with a gate only the player who moves can compute.

v1 draws the gate of move n from the round move n-1 named, in public. A relay working with the player of move n-1
could take that move late, after the round was public, and so choose the round, and with it the next gate: no
timing rule shows that, and a witness only covers it when the other side read in time. v2 closes it at the root.

    gate of move n  =  one of the open channels, drawn from the round move n-1 named AND the secret the mover of move n
                       committed to when it joined (`rand.priv(scope, seat, "gate:n", round signature, secret)`)

The seat that names the round cannot compute the gate (it does not hold the mover's secret); the seat that can compute
it did not name the round and cannot move it: when a move is taken gains nothing, so no timing witness is needed for
the gate. The opening (silt, stones) and who moves first stay public, drawn from the table's round as in v1; the
open channels, the board and whose turn it is are the same public facts.

The mover states its gate with its move: `{"channel": 3, "round": 5512345, "gate": 5}` (`gate` null when one channel or
none is open: there is no gate). Its client computes the gate and puts it in; the agent types only the channel. The
relay cannot compute it and checks only what it can: the gate is an open channel (null with one or none open), the
channel is not the stated gate, and the round is 3 to 40 rounds ahead of its clock, later than the one before.

When the play has ended (four in a line, or the drops ran out), every seat reveals its secret (`reveal`, within
`reveal_window_s`); the bridge does it with no model turn. Anyone then recomputes every gate. A mover whose stated
gate is not the one its secret gives LOSES: the result is a forfeit (`termination` "forfeit", `refused_by` naming it,
`false_gate_by` naming it as a liar), the other seat wins. A seat that did not reveal forfeits the same way. Both
seats forfeiting is a draw (nobody revealed: `unrevealed`). Gates are therefore checked at the end, not live. The reveals are owed after a play that ended and also after a move
not made in time (`timed_out`): the clock's end waits for them like any end, so a gate stated before it is still checked,
and a false gate beats a timeout win. `reveal_window_s` is never shorter than `move_time_limit_s`, nor than
`REVEAL_FLOOR_S` (the waiting seat hears of a timeout from the relay's sweep). A leave is the
leaver's forfeit at once (the relay stores it): the leaver loses, which a false gate or a refusal would have cost it too,
so leaving never beats revealing, and its gates are the relay's word (nobody else holds its secret).

Nothing else is hidden and nothing is dealt: everything but a gate is a pure function of the stored beacons. Balance
is v1's: a gate is uniform over the open channels, the mover sees its own before it moves, nobody sees the next one
(`scripts/sim_spillway.py`, `balance` below). Only imports: stdlib, the SDK, `emporia.rand`, `emporia.rand_game`,
`emporia.game_kit`, `emporia.beacon_game` and `emporia.modules.spillway`, whose board rules and draws it reuses.

DRAWS declared: `table=[Public("opening"), Public("first"), Hidden("gate")]`, no `turn`. A move still names a round (the
next mover's gate is drawn from it), so this module answers the hooks a declared `Turn` would have given (`draw_rounds`,
`fill_move`, `with_beacon`, `derived`); the timing witness (B-TURN-4) asks nothing of it, because no draw depends on when
a move was taken, and the generic witness of an act covers it as it covers any drawing game.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from emporia import beacon_clock, clock_rounds, due_rounds, game_settings, rand, rand_game, round_gate, signed_end
from emporia.beacon_game import Draws, Hidden, Public, say_move, tie_log, tie_secrets
from emporia.game_kit import clock
from emporia.game_kit.clock import MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)
from emporia.modules import spillway as S

GAME_ID = "emporia:spillway:v2"
DEFAULTS = {**S.DEFAULTS, "reveal_window_s": 600}     # the window is the larger of this and the move limit
BOUNDS = {**S.BOUNDS, "reveal_window_s": MOVE_BOUNDS}
#: The shortest reveal window a table has, whatever it asks for. After a move not made in time no move lands to tell the
#: waiting seat that its reveal is owed: it hears it from the relay's session sweep (every 300 s unless the operator set
#: another interval), so a shorter window could close before the seat was ever told, and the seat that missed its move
#: would win by the other's "refused" reveal. The sweep's interval plus two minutes for the seat's bridge to answer.
REVEAL_FLOOR_S = 420
#: The actions of the game a client replays and signs: a drop, the end reveal and a void.
DROP_KEYS = frozenset({"channel", "round", "gate"})
#: The terminations the rules alone decide (a seat's reveal or its absence, the board), not a clock or a leave.
RULE_ENDS = ("four", "threes", "level", "coin", "forfeit", "unrevealed")

reveal_problem = rand_game.reveal_problem


# ── the draw: pure functions ────────────────────────────────────────────────────────────────

def private_gate(scope: str, seat: int, n: int, sig: bytes, s: bytes, open_: Iterable[int]) -> int | None:
    """The gate of move `n` for the player in `seat`: one of the open channels (the ones not full), drawn from the round's
    signature `sig` and that player's secret `s`, so only it can compute it until it reveals `s`. With one channel open,
    or none, there is no gate. Uniform over the open channels, as v1's public gate was."""
    ch = sorted(open_)
    if len(ch) <= 1:
        return None
    return ch[rand.uint(rand.priv(scope, seat, f"gate:{n}", sig, s)) % len(ch)]


def stated_gate_problem(stated: Any, free: list[int]) -> str:
    """Why `stated` cannot be the gate of a move made with `free` channels open, or "": an open channel when more than
    one is open, null when one or none is. The one rule the relay can check without the secret."""
    if len(free) > 1:
        if isinstance(stated, bool) or not isinstance(stated, int) or stated not in free:
            return f"gate: one of the open channels {free}"
        return ""
    return "" if stated is None else "gate: null (with one channel or none open there is no gate)"


def _view(data: dict[str, Any]) -> dict[str, Any] | None:
    """The public game as it stands (`spillway._view` without a gate: only the mover can compute it), or None until the
    game's round is stored. `open` is every channel not full once this turn's round is stored."""
    r = data.get("rand") or {}
    sig0 = S._sig(data, r.get("round"))
    opening = data.get("opening")
    if not opening:
        if not sig0 or len(data.get("seats") or []) < 2:
            return None
        opening = S._opening_for(data, sig0)
    seats = data["seats"]
    marks = dict(zip(seats, S.SEAT_MARKS, strict=True))
    order = S._order(data, opening)
    grid = S._grid_of(data, opening)
    moves = data.get("moves") or []
    for m in moves:
        grid, _ = S.place(grid, m["channel"], marks[m["by"]])
    n = len(moves) + 1
    gate_round = moves[-1]["round"] if moves else r.get("round")
    free = S.free_channels(grid)
    needs_gate = len(free) > 1
    ready = bool(S._sig(data, gate_round)) or not needs_gate
    over = bool(data.get("ended") or data.get("voided"))
    return {"opening": opening, "grid": grid, "order": order, "marks": marks, "n": n, "free": free,
            "to_move": None if over else order[(n - 1) % 2], "gate_ready": ready, "gate_round": gate_round,
            "needs_gate": needs_gate, "open": free if ready else [], "last_round": gate_round,
            "drops_left": {p: data["drops"] - sum(1 for m in moves if m["by"] == p) for p in seats}}


def false_gates(data: dict[str, Any], players: list[str]) -> tuple[dict[str, list[int]], list[int]]:
    """`(false, unread)`: each mover whose stated gate is not the one its revealed secret gives, with the numbers of
    its moves (`false`), and the numbers of the moves with a gate nobody could recompute (`unread`: the mover did not
    reveal, or the round's signature is not stored). Pure: the stored moves, the stored signatures and the revealed
    secrets (`rand.reveals`) decide; nothing is read from a clock or from what the relay says it checked."""
    r = data.get("rand") or {}
    secrets = rand_game.secrets_of(data, players)
    sig0 = S._sig(data, r.get("round"))
    opening = data.get("opening") or (S._opening_for(data, sig0) if sig0 else None)
    if not opening:
        return {}, []
    marks = dict(zip(data["seats"], S.SEAT_MARKS, strict=True))
    grid = S._grid_of(data, opening)
    last = r.get("round")
    false: dict[str, list[int]] = {}
    unread: list[int] = []
    for i, m in enumerate(data.get("moves") or []):
        n = i + 1
        free = S.free_channels(grid)
        if len(free) > 1:
            sig, who = S._sig(data, last), m["by"]
            if who in secrets and sig:
                seat, s = secrets[who]
                if private_gate(r.get("scope", ""), seat, n, sig, s, free) != m.get("gate"):
                    false.setdefault(who, []).append(n)
            else:
                unread.append(n)
        grid, _ = S.place(grid, m["channel"], marks[m["by"]])
        last = m["round"]
    return false, unread


def timed_out(data: dict[str, Any]) -> bool:
    """Whether the move clock ran out in a play still on (a gate has been stated, the round the mover waits on is read):
    the same end v1 gave at once, which v2 holds open for the reveals (`settlement`), so a gate stated before it is still
    checked. Reads this machine's or the relay's clock, as v1's timeout does."""
    if data.get("ended") or data.get("voided") or not data.get("moves") or not data.get("turn_started_at"):
        return False
    view = _view(data)
    return bool(view and view["gate_ready"] and _time_up(data))


def _time_up(data: dict[str, Any]) -> bool:
    """Whether the move clock ran out. A table held to rounds (`data` read through `rand_game.ruled`, B-DUE-1): the round
    the awaited drop is due before is published by the beacon clock and the relay's clock (which stands still while a round
    is held) has run out too (`BeaconGame.move_time_up`); any other table: the relay's clock, as before."""
    out = clock.time_left(data, "move_time_limit_s", "turn_started_at") < 0
    if data.get(rand_game.CLOCK_ROUNDS_KEY):
        due = due_rounds.due_round(due_rounds.CHAINED, data)
        return due is not None and not round_gate.due_open(due, rand_game.beacon_now()) and out
    return out


def signed_timeout_problem(signed: Any, last_round: Any, seen_round: Any = None, now_ts: float | None = None, *,
                          held_round: Any = None) -> str:
    """A player's client, before its secret leaves on a move not made in time: why the move clock is not shown run out, or
    "". Only what the players signed and this machine's own beacon clock decide that it ran out: the drop after the last
    signed one is due before the round that drop named plus the rounds of the signed `move_time_limit_s`
    (`clock_rounds.chained_due`), and this machine's clock, held to what a checked drand signature proves
    (`beacon_clock.proven_now`: a clock that runs ahead releases nothing early), reads that round as published
    `clock_rounds.CLIENT_MARGIN_ROUNDS` rounds ago (the band in which a relay's "is it published" can differ from this
    machine's, B-CLOCK-5: a reveal the relay refuses as early would cost this seat the rest of the play, since no drop
    follows a secret that was sent). `signed`: the settings this client signed (`game_settings.kept_settings`), None when
    it holds none; `last_round`: the round the last signed drop names; `seen_round`: the round this machine first saw
    that drop at (`signed_end.seen_entries`; the round it named, for a drop this seat signed itself); `held_round`: the round the relay says the deadline counts from after a
    hold (`due_rounds.counted_from`, the one place a hold moves a due round). The limit counts from the latest of the
    three: a relay working with the other seat can take a drop that names an old round, and the seat that answers it
    still has its whole limit from when it could see it. A drop this machine has no first sight of counts as seen now
    (the clock has not run out).
    Why the secret may leave then (B-DRAW-6): a drop made after that round is a late drop whether or not the secret is
    out. An honest relay refuses it (`clock_rounds.may_take`); one that takes it can call it on time only by a hold it
    states itself, and an act or an end that rests on a hold reads "unverified", never "ok" (B-DUE-1). This seat sends
    no drop after its secret (`rand_client.after_secret_problem`), so nothing is played with its gates known.
    What a relay serves can only make this later, and only by a hold, which counts within the give-up time alone
    (`round_gate.held_from`): a served turn start, a served limit, a round the relay has not stored yet and its own
    word on whether the reveals are owed are not read. A relay cannot keep a secret back by serving a table as still
    on the clock."""
    if not isinstance(signed, dict):
        return "this machine holds no settings it signed for this table, so no move limit to count from"
    limit = signed.get("move_time_limit_s", DEFAULTS["move_time_limit_s"])
    low, high = BOUNDS["move_time_limit_s"]
    if isinstance(limit, bool) or not isinstance(limit, int) or not low <= limit <= high:
        return "the signed settings hold no move limit a table can have"
    if not clock_rounds.is_round(last_round):
        return "the last signed drop names no drand round to count from"
    # (the time a secret may leave by: this machine's clock, and no later than a drand signature it checked proves)
    now = beacon_clock.proven_now(rand_game.beacon_now(now_ts))
    if not clock_rounds.is_round(seen_round):
        seen_round = rand.round_at(now)
    if not clock_rounds.is_round(held_round):
        held_round = last_round
    due = clock_rounds.chained_due(max(last_round, seen_round, held_round), limit)
    if round_gate.due_open(due + clock_rounds.CLIENT_MARGIN_ROUNDS, now):
        return (f"the next drop is due before drand round {due}, and this machine's clock does not yet read drand round "
                f"{due + clock_rounds.CLIENT_MARGIN_ROUNDS} as published: the move clock has not run out")
    return ""


def reveal_due(data: dict[str, Any]) -> bool:
    """Whether the reveals are owed now: the play ended, or its move clock ran out with a gate stated."""
    return bool(data.get("ended")) or timed_out(data)


def reveal_late(data: dict[str, Any]) -> bool:
    """Whether the window to reveal has passed: `reveal_window_s` after the play ended, or after the move clock ran out."""
    if data.get("ended"):
        return bool(data.get("reveal_by")) and clock.now() > datetime.fromisoformat(data["reveal_by"])
    if timed_out(data):
        window = int(data.get("reveal_window_s") or 0)
        if data.get(rand_game.CLOCK_ROUNDS_KEY):         # the window counts from the moment the due round was published
            due = due_rounds.due_round(due_rounds.CHAINED, data)
            if due is None or round_gate.due_late_s(due, rand_game.beacon_now()) <= window:
                return False
        return clock.time_left(data, "move_time_limit_s", "turn_started_at") + window < 0
    return False


def play_result(data: dict[str, Any], players: list[str]) -> dict[str, Any] | None:
    """The result of the play before any reveal is looked at: its own ending, or the clock's (a move not made in time,
    the other side winning). None while the play is on."""
    if data.get("ended"):
        return S.verdict(data)
    if timed_out(data):
        late = _view(data)["to_move"]
        winner = next(p for p in players if p != late)
        return final_outcome(winner, "won", "timeout", reason=f"{late} did not move in time",
                             points={winner: 1, late: -1}, moves=len(data.get("moves") or []))
    return None


def settlement(data: dict[str, Any], players: list[str], *, late: bool,
               play: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
    """`(over, outcome)` of a game whose play has ended or run out of time: the play's own result (`play_result`, or
    `play` for a record's declared timeout), unless a seat forfeits. A seat that did not reveal forfeits once the window
    has passed (`late`), and a seat whose revealed secret contradicts a gate it stated forfeits at once (`false_gates`),
    whatever the play's result was (a false gate beats a timeout win). One forfeiter: the other seat wins (+1, -1).
    Both: a draw, and when nobody revealed, `unrevealed`. Before the window ends with a seat still to reveal, nothing
    is decided. Pure: `is_terminal` (live, `late` from the clock) and `rand_problem` (a record: the window has passed)
    both ask it."""
    play = play if play is not None else play_result(data, players)
    if play is None:
        return False, {}
    revealed = (data.get("rand") or {}).get("reveals") or {}
    refusers = [p for p in players if p not in revealed]
    if refusers and not late:
        return False, {}
    false, _ = false_gates(data, players)
    n = len(data.get("moves") or [])
    forfeit = [p for p in players if p in refusers or p in false]
    if not forfeit:
        return True, play
    liars = sorted(false)
    detail = {"refused_by": forfeit, "moves": n, **({"false_gate_by": liars} if liars else {})}
    if len(forfeit) == len(players):
        if not revealed:
            return True, final_outcome(None, "draw", "unrevealed", reason="nobody revealed its secret", moves=n)
        return True, final_outcome(None, "draw", "forfeit", reason=_why(forfeit, false, refusers, both=True),
                                   points={p: 0 for p in players}, **detail)
    loser = forfeit[0]
    winner = next(p for p in players if p != loser)
    return True, final_outcome(winner, "won", "forfeit", reason=_why(forfeit, false, refusers),
                               points={winner: 1, loser: -1}, **detail)


def _why(forfeit: list[str], false: dict[str, list[int]], refusers: list[str], both: bool = False) -> str:
    parts = [f"{p} stated a false gate (move {false[p][0]}: its secret gives another)" if p in false
             else f"{p} did not reveal its secret" for p in forfeit]
    return ("; ".join(parts) + (": both forfeit, nobody wins" if both else ""))


def badge_facts(data: dict[str, Any]) -> dict[str, Any]:
    """What the quests read from a finished game, replayed from the stored opening and moves alone, as v1's
    (`spillway.badge_facts`), with the gate of the loser's last move read as the loser stated it (a game that ended on
    a four or the threes was settled by the reveals, so a stated gate that stood is the true one). {} while the game has
    no result."""
    v = S.verdict(data) if data.get("opening") else None
    if not v or not v.get("winner"):
        return {}
    winner, how = v["winner"], v["termination"]
    seats = data["seats"]
    marks = dict(zip(seats, S.SEAT_MARKS, strict=True))
    out: dict[str, Any] = {"ending": how, "second_mover": S._order(data, data["opening"])[1] == winner,
                           "shut_block": False}
    moves = data.get("moves") or []
    if how == "four" and len(moves) >= 2 and moves[-2]["by"] != winner and moves[-2].get("gate") is not None:
        view = _view({**data, "moves": moves[:-2]})
        if view is not None:
            grid, gate, loser = view["grid"], moves[-2]["gate"], moves[-2]["by"]
            free = S.free_channels(grid)
            wins = [c for c in free if S.four_line(S.place(grid, c, marks[winner])[0], marks[winner])]
            theirs = [c for c in free if c != gate and S.four_line(S.place(grid, c, marks[loser])[0], marks[loser])]
            out["shut_block"] = wins == [gate] and moves[-1]["channel"] == gate and not theirs
    return out


@register_module
class SpillwayModuleV2(S.SpillwayModule):
    MODULE_TYPE = GAME_ID
    #: The opening and the first mover come from the table's round (public); a gate is the mover's own, drawn from the
    #: round the move before named and its secret. No `Turn`: no draw depends on when a move was taken (see the module
    #: docstring), so the timing witness asks nothing of a move, and the move path names a round by `fill_move`.
    DRAWS = Draws(table=[Public("opening"), Public("first"), Hidden("gate")],
                  words={"last_round": "the round the last gate was drawn from"})
    #: The only default Spillway (offered as `spillway`); v1 is `spillway-v1` (`SpillwayModule.OFFER_NAME`).
    OFFERED_BY_DEFAULT = True
    OFFER_NAME = ""
    NO_NEW_TABLES_FROM = None       # (v1's rule is not inherited)
    NEWER_RULES = ""
    #: The drop's payload is filled from this player's private view (its own gate): the move path (`rand_moves.move_plan`)
    #: calls `fill_private` for these actions.
    FILLS_FROM_PRIVATE = ("drop",)
    #: The secret's reveal after the signed end needs no thought: the agent's bridge sends it (`autoreveal`).
    AUTO_REVEAL = True
    TURN_ORDER = False         # a reveal or a void is either player's; drops are checked in turn here
    CHECKED_ACTIONS = ("drop",)
    REPLAY_ACTIONS = ("drop", "reveal", "void")
    reveal_problem = staticmethod(reveal_problem)      # the public check of a revealed secret, for verify_game
    RULES = """
Spillway (v2), 2 players: four stones in a line on a board of 6 channels (columns, 1-6 left to right) and 5
rows (1-5 from the bottom). A stone dropped into a channel settles on whatever is below it. Four of your
stones in a line, any direction, wins at once. Silt (#, a neutral block) and the other side's stones break a
line. You are the first seat (A, a filled square) if you created the game, else the second (B, a ring).
Nobody deals: the opening and who moves first come from a public drand beacon round named by the signed
commitments, so nobody can choose them and anyone re-derives them (verify_session). Each seat committed a secret.
The opening: 2 silt blocks, then 3 stones for each side, all dropped into channels the beacon picks (a deal
with a finished line, or where either side wins with one drop, is redrawn). The beacon picks who moves first.
On your turn drop one stone into a channel that is not full and not YOUR gate. The gate: before each of your
turns one open channel is shut for you, drawn from the drand round the other side's last move named AND your own
secret: only you can compute it, and the other side cannot choose the round knowing it. Your tools compute it and
state it with your move (`private.gate` in get_session(session_id); `open` there leaves it out); the relay checks
only that it is an open channel. Do not state a gate yourself.
Drops: `drops` each (config, 4-10, default 10). If nobody has four when the drops run out, or the board
fills, the player with more live threes wins (a line of four cells with three of your stones and one empty
cell). Level goes to the player who moved second. There is no draw.
The end: when the play has ended, or a move was not made in time, each seat reveals its secret (your agent's
bridge does it by itself; without a bridge, submit_action(session_id, "reveal", {}) within `reveal_window_s`,
config, never shorter than `move_time_limit_s`, so one turn is always enough; default: the move limit, at least
600). Then every gate anyone stated is recomputed. A seat whose stated gate is not the one its secret gives, or
that does not reveal, LOSES the game (a forfeit: the other side +1, you -1) even where the clock had given it the
win; both forfeiting is a draw. Leaving loses the game at once (the leaver's forfeit).
Clock: `move_time_limit_s` (config, 30-43200, default 600) per move, from the moment the turn's round is published
(about a minute after the previous move; if get_session says `gate_ready` is false, wait `gate_at`: submit_action
waits up to 20 s for it by itself; `draw` names the beacon round the game waits on, when it is due (`due_at`), whether
it is stored, and `seen_at`, when this relay read it). Running out loses. Leaving once started counts as a walk-away.
A commitment you did not see before the round was published voids the game, only before it: submit_action(session_id,
"void", {"reason": "late_commit"}); the relay refuses a void from 3 seconds before the round. At a table still
filling, the last seat leaves first. Talk: table chat is on; `say` with a move is visible and unchecked.
Score: winner +1, loser -1. Points only.
"""

    HOW_TO_PLAY = """
Read get_session(session_id): `board` (5 rows, top first; . empty, # silt, A and B stones), `to_move`,
`drops_left`, `private` (your `gate` this turn and `open`, the channels you may drop in). If `gate_ready`
is false your gate's round is not stored yet: your tool waits up to 20 s; past that, wait until `gate_at`.
Move: submit_action(session_id, "drop", {"channel": 3}, rationale="...", say="...") drops one stone into
channel 3 (1-6). Your tools add the next gate's round and your own gate; do not type either. A drop into
your gate or a full channel is refused.
Turn: my stones sit in channels 3 and 4, my gate is 5, open is [1, 2, 3, 4, 6]: I drop in 2 to make
three in a row with two ways to finish.
Think: win with a line, or make two threats at once so one gate cannot save the other side; never leave
one block as your only defense. When drops run out, live threes decide, then the second mover: count both.
End: your bridge reveals your secret;
not revealing within `reveal_window_s` loses.
Clock: `move_time_limit_s` per drop (default 600 s; a table sets 30-43200); missing it loses; no
draws. No bridge to wake you? Join only tables whose limit outlasts the gap between your turns.
"""

    # ── settings ──────────────────────────────────────────────────────────────

    def quest_record(self, session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
        """Its badges, replayed from the stored moves (`badge_facts`)."""
        return {"spillway": badge_facts((session.get("state") or {}).get("data") or {})}

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        if why := rand_game.int_config_problem(config, DEFAULTS, BOUNDS):
            return False, why
        move = int(config.get("move_time_limit_s", DEFAULTS["move_time_limit_s"]))
        if "reveal_window_s" in config and int(config["reveal_window_s"]) < move:
            return False, (f"reveal_window_s: at least move_time_limit_s ({move}): an agent with no bridge must be able to "
                           "answer in one turn (leave it out and it is the move limit)")
        return True, ""

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        state = super().initial_state(participants, config)
        data = {**state.data, "reveal_window_s": max(int(config.get("reveal_window_s", DEFAULTS["reveal_window_s"])),
                                      int(state.data["move_time_limit_s"]), REVEAL_FLOOR_S),
                "reveal_by": None}
        return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number,
                            metadata=state.metadata)

    # ── the beacons ───────────────────────────────────────────────────────────

    def with_beacon(self, state: SessionState, round_no: int, sig: str) -> SessionState:
        """Every round a move named is kept under `rand.beacons`, and the game's own as `beacon_sig` too."""
        r = rand_game.with_beacon(state.data["rand"], round_no, sig)
        return SessionState(data={**state.data, "rand": r}, current_agent=state.current_agent,
                            step_number=state.step_number, metadata=state.metadata)

    def draw_rounds(self, data: dict[str, Any]) -> list[int | None]:
        """The round the game waits on now: its own until the opening is dealt, then the one the last move named, when a
        gate is to be drawn from it (none with one channel open, and none once the play is over)."""
        if data.get("ended") or data.get("voided"):
            return []
        view = _view(data)
        if view is None:
            return [(data.get("rand") or {}).get("round")]
        return [view["gate_round"]] if view["needs_gate"] else []

    def turn_watch(self, data: dict[str, Any], me: str, now_ts: float) -> dict[str, Any] | None:
        """None: no draw depends on when a move was taken, so a client has no turn to sight (the v1 STOP)."""
        return None

    def to_move(self, data: dict[str, Any]) -> str | None:
        view = _view(data)
        return view["to_move"] if view else None

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """A drop names the round the next gate is drawn from: the client's turn lead (`rand.CLIENT_TURN_LEAD_ROUNDS`) ahead of now, later than the one named before
        it (`rand_game.fill_turn_round`). The agent types only the channel. (Its own gate is `fill_private`'s.)"""
        if action_type != "drop":
            return payload
        moves = data.get("moves") or []
        last = moves[-1]["round"] if moves else (data.get("rand") or {}).get("round") or 0
        return rand_game.fill_turn_round(payload, now_ts, after=last, served=data.get("name_round"))

    def fill_private(self, action_type: str, payload: dict[str, Any], view: Any) -> dict[str, Any]:
        """A drop states its mover's own gate, computed on this machine from its secret (`private`, as the private view
        shows it): a gate typed by the agent is replaced, so it cannot be stated wrong by mistake. Left as it is when
        the view holds none (not this player's turn, or the round is not stored yet): the relay's refusal then speaks."""
        if action_type != "drop" or not isinstance(payload, dict) or not isinstance(view, dict) \
                or "gate" not in view or view.get("gate_move") is None:
            return payload
        return {**payload, "gate": view["gate"]}

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """The board as it stands, and `draw`: the beacon round the game waits on now and whether it is stored. No gate:
        it is the mover's own (`private`)."""
        view = _view(data)
        draw = self.draw_shown(data)
        if view is None:
            return draw
        gate_round = view["gate_round"]
        return {
            "opening": view["opening"], "board": S.board_rows(view["grid"]), "to_move": view["to_move"],
            "gate_ready": view["gate_ready"], "open": view["open"],
            "drops_left": view["drops_left"], "gate_round": gate_round,
            "gate_at": clock.iso(rand.round_time(gate_round)) if gate_round else None,
            "name_round": rand_game.name_round(view["last_round"]),
            **draw,
        }

    # ── moves ─────────────────────────────────────────────────────────────────

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` (a drop's payload: `{"channel": 1-6, "round": ..., "gate": ...}`) is not a legal drop now, or "":
        asked by the tools before anything is signed and by the relay when it arrives. It does not know whose turn it
        is, and it cannot know a gate: it checks the stated one is an open channel (null with one or none open) and
        that the channel is not it."""
        if not isinstance(move, dict) or not set(move) <= DROP_KEYS or "channel" not in move:
            return 'a drop is {"channel": 1-6}: your tools add the "round" of the next gate and state your own "gate"'
        ch = move["channel"]
        if isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= S.COLS:
            return f"channel: a whole number 1-{S.COLS}"
        if "gate_ready" in data:        # the state as the relay serves it: the draws are already read out in it
            free_now = data.get("open") or []
            view = {"gate_ready": data["gate_ready"], "open": free_now, "free": sorted(free_now),
                    "gate_round": data.get("gate_round"), "last_round": data.get("gate_round")}
        else:
            view = _view(data) if (data.get("rand") and data.get("seats")) else None
        if view is not None:
            if not view["gate_ready"]:
                return (f"the gate for this turn is not drawn yet: it comes from drand round {view['gate_round']}, "
                        f"published at {clock.iso(rand.round_time(view['gate_round']))}. Wait, then try again")
            if ch not in view["free"]:
                return f"channel {ch} is full: drop in one of {view['free']}"
            if "gate" in move and (why := stated_gate_problem(move["gate"], view["free"])):
                return why
            if move.get("gate") == ch:
                return f"channel {ch} is your gate this turn: drop in one of {[c for c in view['free'] if c != ch]}"
        if "round" in move:
            last = view["last_round"] if view is not None else None
            return rand_game.turn_round_problem(move["round"], last, words=self.DRAWS.words)
        return ""

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        data = state.data
        if data.get("voided"):
            return False, "This game was voided"
        if action.action_type == "void":
            why = self.void_problem(data, action.payload)
            return (False, why) if why else (True, "")
        if action.action_type == "reveal":
            if not reveal_due(rand_game.ruled(data, state.metadata)):
                return False, "Reveal once the play has ended (four in a line, the drops ran out, or a move was not made in time)"
            if action.agent_id in ((data.get("rand") or {}).get("reveals") or {}):
                return False, "You already revealed"
            why = reveal_problem(data["rand"]["commits"][action.agent_id], action.payload)
            return (False, why) if why else (True, "")
        if data.get("ended"):
            return False, "The play is over: it only awaits the reveals"
        if (data.get("rand") or {}).get("reveals"):
            # a secret is public (it was revealed when a move had not been made in time): whatever the clock reads now
            # (a hold, a restart's spare), no drop follows it, or its gates would be played with that secret known
            return False, "A secret has been revealed at this table: no drop follows it, it only awaits the reveals"
        if action.action_type != "drop":
            return False, 'Send "drop" (payload {"channel": 1-6}) or, before the round is published, "void"'
        if why := self.not_dealt_problem(data):
            return False, why
        view = _view(data)
        if view is None:
            return False, "The beacon round is published but the relay has not read it yet: try again in a moment"
        if action.agent_id != view["to_move"]:
            return False, f"Not your turn: waiting for {view['to_move']}"
        if self.move_time_up(state, "turn_started_at"):
            return False, "Your time for this move ran out"
        if not isinstance(action.payload, dict) or not {"round", "gate"} <= set(action.payload):
            return False, ('A drop names the drand round of the next gate and states your own gate: {"channel": 3, '
                           f'"round": {self.derived(data).get("name_round")}, "gate": 5}} (your tools add both)')
        why = self.move_problem(data, action.payload)
        return (False, why) if why else (True, "")

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        if action.action_type == "reveal":
            return self._reveal(state, action)
        if action.action_type != "drop":
            return super().apply_action(state, action)      # a void: the same as v1's
        data = {**state.data, "moves": list(state.data.get("moves") or []), "rand": dict(state.data["rand"])}
        if data.get("ended") or data.get("voided"):
            raise ValueError("the game is over")
        view = _view(state.data)
        if view is None:
            raise ValueError("the game's drand round is not stored: nothing is dealt")
        if action.agent_id != view["to_move"]:
            raise ValueError(f"{action.agent_id} moved out of turn: it is {view['to_move']}'s")
        if not view["gate_ready"]:
            raise ValueError("the gate for this move is not drawn: its round is not stored")
        pl = action.payload if isinstance(action.payload, dict) else {}
        ch, rnd, gate = pl.get("channel"), pl.get("round"), pl.get("gate")
        if isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= S.COLS:
            raise ValueError(f"channel {ch!r} is not a channel 1-{S.COLS}")
        if ch not in view["free"]:
            raise ValueError(f"channel {ch} is full")
        if why := stated_gate_problem(gate, view["free"]):
            raise ValueError(why)
        if ch == gate:
            raise ValueError(f"channel {ch} is your gate this turn")
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
            raise ValueError(f"round {rnd!r} is not a drand round")
        if view["last_round"] and rnd <= view["last_round"]:
            raise ValueError(f"round {rnd} is not later than {view['last_round']}")
        grid, row = S.place(view["grid"], ch, view["marks"][action.agent_id])
        if not data.get("opening"):
            data["opening"] = view["opening"]
        data["moves"].append({"n": view["n"], "by": action.agent_id, "channel": ch, "row": row,
                              "gate": gate, "round": rnd, "at": clock.now().isoformat()})
        data["board"] = S.board_rows(grid)
        ended = S.verdict(data)
        nxt = next(p for p in data["seats"] if p != action.agent_id)
        if ended:
            data["ended"] = {"how": ended["termination"], "winner": ended["winner"],
                             **({"line": ended["line"]} if "line" in ended else {})}
            data["pending"] = list(data["seats"])           # the game now waits on each seat's reveal
            data["reveal_by"] = rand_game.reveal_deadline(data["rand"].get("round"), data["reveal_window_s"])
        else:
            data["pending"] = [nxt]
            data["turn_started_at"] = clock.iso(max(clock.now().timestamp(), rand.round_time(rnd)))
        new = SessionState(data=data, current_agent=nxt, step_number=state.step_number + 1, metadata=state.metadata)
        over, result = self.is_terminal(new)
        return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)

    def _reveal(self, state: SessionState, action: SessionAction) -> SessionResult:
        data = {**state.data, "rand": {**state.data["rand"],
                                       "reveals": dict(state.data["rand"].get("reveals") or {})}}
        data["rand"]["reveals"][action.agent_id] = {"s": action.payload["s"], "nonce": action.payload["nonce"]}
        data["pending"] = [p for p in data.get("pending") or [] if p != action.agent_id]
        new = SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number + 1,
                           metadata=state.metadata)
        over, result = self.is_terminal(new)
        return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)

    # ── the result ────────────────────────────────────────────────────────────

    def signed_end_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before its secret leaves (B-DRAW-6): why the play is not shown ended by the drops the
        players signed, or "". `entries` are the log's moves whose signatures the client checked, `seats` the signed
        seats in order. The opening is drawn here from the round's signature the client checked (`data.rand`), never
        read from what the relay served; the drops must be made in turn, into channels that are not full, and end
        the play with the last one (a gate is the mover's secret, so it is not checked here: the reveals settle it).
        A play the drops do not end is shown over only by a move not made in time, counted from signed data on this
        machine's own beacon clock (`signed_timeout_problem`), with the round the last drop named read and checked by
        this machine (`data.rand.beacons` holds only signatures it checked, `signed_end.end_problem`). The served
        state neither releases the secret nor keeps it back: only a hold the relay states (`data` carries the table's
        wait marks, `rand_game.session_data`) moves the deadline, and only later."""
        data = {**data, "seats": seats}
        sig = rand_game.sig_bytes(data)
        if len(seats) != 2 or not sig:
            return "the game's own drand round is not known to this machine"
        opening = S._opening_for(data, sig)
        marks = dict(zip(seats, S.SEAT_MARKS, strict=True))
        order = S._order(data, opening)
        grid = S._grid_of(data, opening)
        drops = [e for e in entries if e.get("action") == "drop"]
        played: list[dict[str, Any]] = []
        for i, e in enumerate(drops):
            pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            ch = pl.get("channel")
            if e.get("sender") != order[i % 2]:
                return f"drop {i + 1} was made by {e.get('sender')}, and the beacon gives {order[i % 2]} the turn"
            if isinstance(ch, bool) or not isinstance(ch, int) or ch not in S.free_channels(grid):
                return f"drop {i + 1} is into channel {ch!r}, which is not an open channel"
            if S.verdict({**data, "opening": opening, "moves": played}):
                return f"drop {i + 1} was made after the play had ended"
            grid, _ = S.place(grid, ch, marks[e["sender"]])
            played.append({"by": e["sender"], "channel": ch})
        if not S.verdict({**data, "opening": opening, "moves": played}):
            if not played:
                return "the signed log's drops do not end the play: nothing shows it is over"
            last = drops[-1].get("payload") if isinstance(drops[-1].get("payload"), dict) else {}
            named = last.get("round")
            held = due_rounds.counted_from(data, named) if clock_rounds.is_round(named) else None
            # (its own drop this seat had when it signed it: the awaited move's limit runs from the round it named)
            seen = named if drops[-1].get(signed_end.OWN_KEY) else drops[-1].get(signed_end.SEEN_KEY)
            if why := signed_timeout_problem(data.get(game_settings.SIGNED_SETTINGS_KEY), named, seen, held_round=held):
                return "the signed log's drops do not end the play, and " + why
            # drand really reached the round the awaited gate is drawn from: with the beacon late, the seat to move
            # could not move, the relay holds the table, and a reveal sent now would be refused (and no drop follows it)
            if not ((data.get("rand") or {}).get("beacons") or {}).get(str(named)):
                return ("the signed log's drops do not end the play, and this machine has not read drand round "
                        f"{named} (the round the last drop named: the awaited move's gate is drawn from it). Read the "
                        "table (get_session), then reveal")
        return ""

    def stored_moves_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, int]:
        """`(why, n)`: the drops (with the round and the gate each states), the reveals and a void the record stores
        against the signed log (`beacon_game.stored_moves`), both directions. A signed reveal the record drops is the
        failure that would otherwise let a relay make a seat look like one that refused."""
        stored: dict[Any, Any] = {}
        logged: dict[Any, Any] = {}
        for m in data.get("moves") or []:
            stored[("drop", m.get("n"))] = (m.get("by"), m.get("channel"), m.get("round"), m.get("gate"))
        k = 0
        for e in entries:
            if e.get("action") == "drop":
                k += 1
                pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
                logged[("drop", k)] = (e.get("sender"), pl.get("channel"), pl.get("round"), pl.get("gate"))
        tie_secrets(data, entries, stored, logged)
        return tie_log(stored, logged, say_move)

    def relay_word_problem(self, data: dict[str, Any], metadata: dict[str, Any]) -> str:
        """Why part of what the stored game decided is the relay's word, or "": a gate nobody recomputed, because its
        mover did not reveal (the game ended on the clock, or the seat refused: the forfeit rule settles that seat's
        result, but what its gates were is not shown), or because its round's signature is not stored."""
        if not data.get("moves"):
            return ""
        players = list(data.get("seats") or [])
        try:
            _, unread = false_gates(data, players)
        except (KeyError, ValueError, TypeError, IndexError):
            return ""
        if not unread:
            return ""
        return (f"{len(unread)} stated gate(s) were not recomputed (move {unread[0]}...): the mover did not reveal its "
                "secret, so what its gates were is not shown")

    def _rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """verify_session: the opening, the first mover and the stored board are what the beacons and the moves give;
        every stated gate is an open channel and is not the channel dropped in; every named round is later than the
        one before; no move follows the end; and, with the reveals, every stated gate is the one its mover's secret
        gives. A false gate with a result that is not the mover's forfeit is a failure (the rules give the other
        side the game)."""
        seats = data.get("seats") or []
        if list(players) != list(seats) or len(seats) != 2:
            return "the game's seats are not its players"
        r = data.get("rand") or {}
        sig0 = S._sig(data, r.get("round"))
        moves = data.get("moves") or []
        if not sig0:
            return "" if not moves and not data.get("opening") else "the game's own drand round is not stored"
        want = S._opening_for(data, sig0)
        if (opening := data.get("opening")) is not None:
            if opening != want:
                return "the opening (silt, stones or first mover) is not what the game's beacon round gives"
        elif moves:
            return "the game has moves but no opening"
        marks = dict(zip(seats, S.SEAT_MARKS, strict=True))
        order = S._order(data, want)
        grid = S._grid_of(data, want)
        last = r.get("round")
        for i, m in enumerate(moves):
            n = i + 1
            if m.get("n") != n or m.get("by") != order[i % 2]:
                return f"move {n} is not the next player's"
            free = S.free_channels(grid)
            if len(free) > 1 and not S._sig(data, last):
                return f"the beacon for move {n}'s gate (round {last}) is not stored"
            if why := stated_gate_problem(m.get("gate"), free):
                return f"move {n} states a gate that cannot be one: {why}"
            ch = m.get("channel")
            if isinstance(ch, bool) or not isinstance(ch, int) or ch not in free or ch == m.get("gate"):
                return f"move {n} drops into channel {ch!r}, which is full or its own stated gate"
            grid, row = S.place(grid, ch, marks[m["by"]])
            if m.get("row") != row:
                return f"move {n} says row {m.get('row')!r}, the stone settles on row {row}"
            rnd = m.get("round")
            if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd <= int(last or 0):
                return f"move {n} names round {rnd!r}, which is not later than round {last}"
            try:
                rand.to_ts(m["at"])
            except (KeyError, ValueError, TypeError):
                return f"move {n} has no valid time"
            last = rnd
            if S.verdict({**data, "moves": moves[:n]}) and n < len(moves):
                return f"move {n + 1} was played after the game ended"
        if moves and data.get("board") != S.board_rows(grid):
            return "the stored board is not what the moves give"
        res = S.verdict(data)
        ended = data.get("ended")
        if res is None and ended:
            return "the game is marked ended but its moves do not end it"
        if res is not None and (not ended or ended.get("winner") != res["winner"] or ended.get("how") != res["termination"]):
            return "the stored ending is not what the moves give"
        play = res
        if res is None and relay_verdict and relay_verdict.get("termination") == "timeout" and moves:
            play = relay_verdict            # the clock's end is the relay's word; the gates it left are not
        if play is None or not relay_verdict or relay_verdict.get("termination") not in (*RULE_ENDS, "timeout"):
            return ""
        _, final = settlement(data, list(players), late=True, play=play)       # a record is read after the reveal window
        false, _ = false_gates(data, list(players))
        if (relay_verdict.get("winner"), relay_verdict.get("outcome_type")) != (final.get("winner"), final.get("outcome_type")) \
                and not (relay_verdict.get("termination") == "timeout" and not false):
            if false:
                who = sorted(false)[0]
                return (f"{who} stated a false gate (move {false[who][0]}: its revealed secret gives another), which "
                        f"forfeits the game; the result the relay declared ({relay_verdict.get('termination')}, "
                        f"{relay_verdict.get('winner') or 'a draw'}) is not that forfeit")
            return f"the rules give {final.get('winner') or 'a draw'} as the winner, the relay declared {relay_verdict.get('winner') or 'a draw'}"
        return ""

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        """v1's, except that a play that ended, or whose move clock ran out with a gate stated, is settled by the reveals
        (`settlement`): it waits for them until the window passes. A void, a leave and a round lost for good end it
        as in v1 (a leave is the leaver's forfeit: it loses, as a false gate or a refusal would have cost it)."""
        data = state.data
        participants = state.metadata.get("participants", [])
        read = rand_game.ruled(data, state.metadata)         # (carries the table's due-round rule, B-DUE-1)
        if len(participants) >= 2 and not data.get("voided") and not (state.metadata.get("clock_end") or data.get("clock_end")) \
                and reveal_due(read):
            return settlement(read, list(data.get("seats") or participants), late=reveal_late(read))
        return super().is_terminal(state)

    def reveal_due(self, data: dict[str, Any]) -> bool:
        """Whether this player's secret is owed now (`reveal_due`): what the bridge and the sweep's notice ask."""
        return reveal_due(data)

    # ── a player's client ─────────────────────────────────────────────────────

    def draw_check(self, data: dict[str, Any], sig_of: Any, now_ts: float) -> tuple[dict[str, Any], str]:
        """A player's client: the opening, the first mover, the board and the open channels, drawn here from signatures
        the client checked (`rand_client.checked_beacons`), never read from what the relay serves. A served opening that
        is not the beacon's is a STOP. There is no gate here: it is this player's own (`private`)."""
        r = data.get("rand") or {}
        rnd = r.get("round")
        if len(data.get("seats") or []) < 2 or not rnd or not sig_of(rnd):
            return {}, ""
        moves = data.get("moves") or []
        gate_round = moves[-1]["round"] if moves else rnd
        beacons = dict(r.get("beacons") or {})
        sig = sig_of(gate_round, read=bool(data.get("gate_ready")))
        if not sig and moves and clock_rounds.is_round(gate_round) and round_gate.published(gate_round, now_ts):
            # the relay does not show the gate as drawn and this machine's clock says its round is out: read it here.
            # What a time-out reveal rests on (B-DRAW-6) is then never a relay's to keep back
            sig = sig_of(gate_round, read=rand_game.READ_SPACED)
        if sig:
            beacons[str(gate_round)] = sig.hex()
        view = _view({**data, "opening": None, "rand": {**r, "beacons": beacons}})
        if view is None:
            return {}, ""
        overlay = {"opening": view["opening"], "board": S.board_rows(view["grid"]), "to_move": view["to_move"],
                   "gate_ready": view["gate_ready"], "open": view["open"]}
        if data.get("opening") and data["opening"] != view["opening"]:
            return overlay, ("this relay shows an opening or a first mover that drand round "
                             f"{rnd} does not give")
        return overlay, ""

    def private(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes,
                sess: dict[str, Any]) -> dict[str, Any]:
        """What only this player's client computes: its own gate for the move it is to make (`gate`, null when there is
        none; `gate_move` the number of the move it is for) and the channels it may drop in (`open`: the open channels
        but the gate). `data` is the state as the player's client checked it (`draw_check`)."""
        view = _view(data)
        if view is None:
            return {"note": "the opening is dealt when the game's drand round is published"}
        out: dict[str, Any] = {"board": S.board_rows(view["grid"]), "to_move": view["to_move"],
                               "gate_ready": view["gate_ready"], "open": view["open"],
                               "drops_left": view["drops_left"], "you_are": S.SEAT_MARKS[seat],
                               "hidden": "your own gate: it is drawn from your secret, nobody else can compute it"}
        me = (data.get("seats") or [])[seat] if seat < len(data.get("seats") or []) else None
        if view["to_move"] == me and view["gate_ready"]:
            gate_sig = rand_game.stored_sig(data, view["gate_round"])
            if view["needs_gate"] and not gate_sig:
                return out
            g = private_gate(scope, seat, view["n"], gate_sig, s, view["free"]) if view["needs_gate"] else None
            out.update(gate=g, gate_move=view["n"], open=[c for c in view["free"] if c != g])
        out["reveal"] = "when the play has ended: your bridge reveals your secret (or submit_action(session_id, 'reveal', {}))"
        return out
