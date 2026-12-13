"""Spillway (`emporia:spillway:v1`), 2 players: four stones in a line on a 6 x 5 board, with chance from drand.

Channels (columns) 1-6 left to right, rows 1-5 from the bottom. A stone dropped into a channel settles on
whatever is below it. Four of your stones in a line, any direction, wins at once. Only imports: stdlib, the
SDK, `emporia.rand` and `emporia.rand_game`.

Chance, and nothing hidden. The opening (2 silt blocks, then 3 stones for each side, dropped into channels the
beacon picks), who moves first, and the *gate* (the one open channel shut for a turn) all come from drand
rounds. Each player signs a commitment naming a round before it exists (`emporia:rand:v1`, as every dealt game);
the game's round `R0` is the latest of the two. The gate for move n is drawn from the round the previous move
named in its own signed payload (`{"channel": 3, "round": 5512345}`), which the relay takes only when it lies
3 to 40 rounds ahead of its own clock (corrected by the beacon when it runs slow): a player alone cannot choose
a round after it is seen. A relay working with a player could take that player's move late; a client that saw the
move still to come once its round was public stops the game (`rand_client.turn_sight`), and every move carries a
witness (`emporia.turn_witness`): the other seat signs the log head it read and the drand round it first read it at,
so a record shows each round was named before it was public (B-TURN-4).
No secret is used or revealed. Everything here is a pure function of the stored beacons, so anyone re-derives it
(`rand_problem`) and replays the signed log (`REPLAY_WITH_RAND`).

`drops` stones each (4-10, default 10). Nobody with four when the drops run out (or the board fills): the player
with more *live threes* (a line of four cells holding three of your stones and one empty cell) wins; level goes
to the player who moved second. There is no draw. Result: winner +1, loser -1.

BALANCE (measured with `scripts/sim_spillway.py`, 3 seeds x 3000 games each, 9000 per cell, look-ahead bot v itself;
"first" = share of games the first mover wins, +- standard error of the pooled rate; look2 v greedy = look2's wins):

    level rule      drops   first mover wins (95 %)       look2 v greedy   ended by (four / threes / level or coin)
    coin flip         7     57.0 +- 0.5 (55.9 - 58.0)     85.6 %           1684 / 4818 / 2498
    coin flip         8     56.5 +- 0.5 (55.4 - 57.5)     85.3 %           2493 / 4412 / 2095
    coin flip         9     55.3 +- 0.5 (54.2 - 56.3)     84.2 %           3825 / 3435 / 1740
    second mover      7     43.4 +- 0.5 (42.4 - 44.4)     -                1684 / 4818 / 2498
    second mover     10     47.5 +- 0.5 (46.5 - 48.5)     83.0 %           6043 / 1683 / 1274

Target 45-55 % first-mover wins and look2 over greedy at least 80 %. A coin flip for a level game (7, 8 or 9 drops)
overshoots: threes favour the first mover, so handing half the level games to it puts it at 55-57 %. The rule in
force is therefore the original one (level goes to the second mover) with `drops` 10, which is inside the target.
`LEVEL_RULE = "coin"` keeps the measured variant, verified by `rand_problem` like the rest; it is not used.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from emporia import due_rounds, rand, rand_game
from emporia.beacon_game import BeaconGame, Draws, Public, Turn
from emporia.game_kit import clock
from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)

BEACON_NAME = rand_game.BEACON_NAME      # the public beacon the game draws from, as `draw` names it
COLS, ROWS = 6, 5
SILT, EMPTY = "#", "."
SEAT_MARKS = ("A", "B")
DEFAULTS = {"drops": 10, "move_time_limit_s": DEFAULT_MOVE_S}
BOUNDS = {"drops": (4, 10), "move_time_limit_s": MOVE_BOUNDS}
DEAL_ATTEMPTS = 64
SILT_BLOCKS = 2
STONES_EACH = 3
# What decides a game that ends with live threes level: "second" (the player who moved second; the rule in force) or
# "coin" (a drand flip, see `level_flip`: measured, not chosen, see BALANCE). The balance report swaps it to measure both.
LEVEL_RULE = "second"

Cell = tuple[int, int]          # (channel 1-6, row 1-5)
Grid = list[list[str]]          # grid[channel - 1][row - 1]


# ── the board: pure functions ───────────────────────────────────────────────────────────────

def lines(cols: int = COLS, rows: int = ROWS) -> list[tuple[Cell, ...]]:
    """Every line of four cells, in all four directions."""
    out: list[tuple[Cell, ...]] = []
    for ch in range(1, cols + 1):
        for r in range(1, rows + 1):
            for dc, dr in ((1, 0), (0, 1), (1, 1), (1, -1)):
                cells = tuple((ch + i * dc, r + i * dr) for i in range(4))
                if all(1 <= c <= cols and 1 <= rr <= rows for c, rr in cells):
                    out.append(cells)
    return out


LINES = lines()


def empty_grid() -> Grid:
    return [[EMPTY] * ROWS for _ in range(COLS)]


def _at(grid: Grid, cell: Cell) -> str:
    return grid[cell[0] - 1][cell[1] - 1]


def free_channels(grid: Grid) -> list[int]:
    """The channels that are not full, ascending."""
    return [c + 1 for c in range(COLS) if grid[c][ROWS - 1] == EMPTY]


def drop_row(grid: Grid, channel: int) -> int | None:
    """The row a stone dropped into `channel` settles on, or None when the channel is full."""
    col = grid[channel - 1]
    return col.index(EMPTY) + 1 if EMPTY in col else None


def place(grid: Grid, channel: int, mark: str) -> tuple[Grid, int]:
    """A copy of `grid` with a `mark` dropped into `channel`, and the row it took. Raises when the channel is full."""
    row = drop_row(grid, channel)
    if row is None:
        raise ValueError(f"channel {channel} is full")
    out = [list(c) for c in grid]
    out[channel - 1][row - 1] = mark
    return out, row


def four_line(grid: Grid, mark: str) -> list[list[int]] | None:
    """The first line of four `mark` stones, as [[channel, row], ...], or None."""
    for line in LINES:
        if all(_at(grid, c) == mark for c in line):
            return [list(c) for c in line]
    return None


def live_threes(grid: Grid, mark: str) -> int:
    """Lines of four cells that hold three of `mark` and one empty cell."""
    n = 0
    for line in LINES:
        cells = [_at(grid, c) for c in line]
        if cells.count(mark) == 3 and cells.count(EMPTY) == 1:
            n += 1
    return n


def can_win_in_one(grid: Grid, mark: str) -> bool:
    """Whether some drop by `mark` makes four in a line (a gate is not considered)."""
    for ch in free_channels(grid):
        g, _ = place(grid, ch, mark)
        if four_line(g, mark):
            return True
    return False


def board_rows(grid: Grid) -> list[str]:
    """Five strings, top row first: `.` empty, `#` silt, `A`, `B`."""
    return ["".join(grid[c][r - 1] for c in range(COLS)) for r in range(ROWS, 0, -1)]


# ── the draws: pure functions ───────────────────────────────────────────────────────────────

def deal(scope: str, sig: bytes) -> dict[str, Any]:
    """The opening from the game's round: `{"silt": [[ch, row], ...], "stones": [seat A's, seat B's], "attempt": a}`.
    Placement i of attempt a drops into `open[pick("deal:a:i")]` (the channels not full, ascending); the first
    attempt with no finished line and no one-drop win for either side is taken. After 64 refusals, two silt
    blocks alone (drawn as attempt 64)."""
    for attempt in range(DEAL_ATTEMPTS + 1):
        grid = empty_grid()
        silt: list[list[int]] = []
        stones: list[list[list[int]]] = [[], []]
        for i in range(SILT_BLOCKS + 2 * STONES_EACH):
            if attempt == DEAL_ATTEMPTS and i >= SILT_BLOCKS:
                break
            open_ = free_channels(grid)
            ch = open_[rand_game.pick(scope, f"deal:{attempt}:{i}", sig, len(open_))]
            mark = SILT if i < SILT_BLOCKS else SEAT_MARKS[(i - SILT_BLOCKS) % 2]
            grid, row = place(grid, ch, mark)
            if i < SILT_BLOCKS:
                silt.append([ch, row])
            else:
                stones[(i - SILT_BLOCKS) % 2].append([ch, row])
        if attempt == DEAL_ATTEMPTS or not (
                four_line(grid, "A") or four_line(grid, "B") or can_win_in_one(grid, "A") or can_win_in_one(grid, "B")):
            return {"silt": silt, "stones": stones, "attempt": attempt}
    raise AssertionError("unreachable")


def first(scope: str, sig: bytes, seats: list[str]) -> str:
    """Who moves first."""
    return seats[rand_game.pick(scope, "first", sig, 2)]


def gate(scope: str, n: int, sig: bytes, open_: list[int]) -> int | None:
    """The channel shut before move `n`, drawn from the round's signature `sig` out of `open_` (the channels not
    full). With one channel open, or none, there is no gate."""
    ch = sorted(open_)
    return ch[rand_game.pick(scope, f"gate:{n}", sig, len(ch))] if len(ch) > 1 else None


def level_flip(scope: str, sig: bytes, seats: list[str]) -> str:
    """Who wins a level game under the coin rule: `seats[pick(scope, "level", sig, 2)]`, from the beacon that drew
    the final move's gate (the round the move before it named; the game's own round for a one-move game)."""
    return seats[rand_game.pick(scope, "level", sig, 2)]


def _level_sig(data: dict[str, Any], n_moves: int) -> bytes:
    """The stored signature the coin is drawn from, for a game that ended after `n_moves` moves: the gate beacon of
    its last move. Falls back to the game's own round when that gate needed no beacon (one channel left)."""
    moves = data.get("moves") or []
    r = data.get("rand") or {}
    rnd = moves[n_moves - 2].get("round") if n_moves >= 2 else r.get("round")
    return _sig(data, rnd) or _sig(data, r.get("round"))


def _grid_of(data: dict[str, Any], opening: dict[str, Any]) -> Grid:
    """The board at the opening: silt and each seat's stones at their cells."""
    grid = empty_grid()
    for ch, row in opening.get("silt") or []:
        grid[ch - 1][row - 1] = SILT
    for mark, agent in zip(SEAT_MARKS, data["seats"], strict=True):
        for ch, row in (opening.get("stones") or {}).get(agent) or []:
            grid[ch - 1][row - 1] = mark
    return grid


def _opening_for(data: dict[str, Any], sig: bytes) -> dict[str, Any]:
    """The opening as the state stores it: stones keyed by agent, and who moves first."""
    scope, seats = data["rand"]["scope"], data["seats"]
    d = deal(scope, sig)
    return {"silt": d["silt"], "stones": {seats[0]: d["stones"][0], seats[1]: d["stones"][1]},
            "first": first(scope, sig, seats), "attempt": d["attempt"]}


def _order(data: dict[str, Any], opening: dict[str, Any]) -> list[str]:
    a, b = data["seats"]
    return [a, b] if opening["first"] == a else [b, a]


_sig = rand_game.stored_sig      # a round's stored signature: under `beacons`, or the game's own in `beacon_sig`


def verdict(data: dict[str, Any]) -> dict[str, Any] | None:
    """The result the rules give from the stored opening and moves alone, or None while the game goes on (the
    clock is not here). A pure function: `is_terminal` and `rand_problem` both ask it."""
    opening = data.get("opening")
    if not opening:
        return None
    seats = data["seats"]
    marks = dict(zip(seats, SEAT_MARKS, strict=True))
    order = _order(data, opening)
    grid = _grid_of(data, opening)
    moves = data.get("moves") or []
    for _i, m in enumerate(moves):
        who = m["by"]
        grid, _ = place(grid, m["channel"], marks[who])
        if line := four_line(grid, marks[who]):
            loser = seats[1] if who == seats[0] else seats[0]
            return _result(data, who, loser, "four", len(moves), line=line, grid=grid)
    if len(moves) < 2 * data["drops"] and free_channels(grid):
        return None
    threes = {p: live_threes(grid, marks[p]) for p in seats}
    a, b = seats
    if threes[a] != threes[b]:
        winner, how = (a, "threes") if threes[a] > threes[b] else (b, "threes")
    elif LEVEL_RULE == "coin":
        winner, how = level_flip((data.get("rand") or {}).get("scope", ""), _level_sig(data, len(moves)), seats), "coin"
    else:
        winner, how = order[1], "level"           # level goes to the player who moved second
    loser = b if winner == a else a
    return _result(data, winner, loser, how, len(moves), threes=threes, grid=grid)


def _result(data: dict[str, Any], winner: str, loser: str, how: str, n: int, *, line: Any = None,
            threes: dict[str, int] | None = None, grid: Grid | None = None) -> dict[str, Any]:
    out: dict[str, Any] = final_outcome(winner, "won", how, points={winner: 1, loser: -1}, moves=n)
    if line is not None:
        out["line"] = line
    if threes is not None:
        out["threes"] = threes
    if how == "four":
        out["reason"] = f"{winner} made four in a line"
    elif how == "threes":
        out["reason"] = f"the drops ran out: {winner} had more live threes"
    elif how == "coin":
        out["reason"] = "the drops ran out with live threes level: a drand coin flip decided"
    else:
        out["reason"] = "the drops ran out with live threes level: the player who moved second wins"
    return out


# ── the view a reader is shown ──────────────────────────────────────────────────────────────

def _view(data: dict[str, Any]) -> dict[str, Any] | None:
    """The game as it stands, from the raw state: None until the game's round is stored. Serves `derived`,
    `move_problem` and the rules checks, so the three always agree."""
    r = data.get("rand") or {}
    sig0 = _sig(data, r.get("round"))
    opening = data.get("opening")
    if not opening:
        if not sig0 or len(data.get("seats") or []) < 2:
            return None
        opening = _opening_for(data, sig0)
    seats = data["seats"]
    marks = dict(zip(seats, SEAT_MARKS, strict=True))
    order = _order(data, opening)
    grid = _grid_of(data, opening)
    moves = data.get("moves") or []
    for m in moves:
        grid, _ = place(grid, m["channel"], marks[m["by"]])
    n = len(moves) + 1
    gate_round = moves[-1]["round"] if moves else r.get("round")
    free = free_channels(grid)
    gate_sig = _sig(data, gate_round)
    needs_gate = len(free) > 1
    ready = bool(gate_sig) or not needs_gate
    g = gate(r.get("scope", ""), n, gate_sig, free) if gate_sig and needs_gate else None
    over = bool(data.get("ended") or data.get("voided"))
    return {"opening": opening, "grid": grid, "order": order, "marks": marks, "n": n, "free": free,
            "to_move": None if over else order[(n - 1) % 2], "gate": g, "gate_ready": ready,
            "gate_round": gate_round, "needs_gate": needs_gate,
            "open": [c for c in free if c != g] if ready else [], "last_round": gate_round,
            "drops_left": {p: data["drops"] - sum(1 for m in moves if m["by"] == p) for p in seats}}


def badge_facts(data: dict[str, Any]) -> dict[str, Any]:
    """What the quests read from a finished game, replayed from the stored opening and moves alone (nothing
    self-reported): `ending` ("four", "threes", "level" or "coin"), `second_mover` (the winner moved second) and
    `shut_block` (the winner made four on the move after the gate had shut the one channel that could stop it:
    before the loser's last drop the winner had exactly one winning channel, that channel was the gate, and the
    loser had no win of its own among the open channels). {} while the game has no result."""
    v = verdict(data) if data.get("opening") else None
    if not v or not v.get("winner"):
        return {}
    winner, how = v["winner"], v["termination"]
    seats = data["seats"]
    marks = dict(zip(seats, SEAT_MARKS, strict=True))
    out: dict[str, Any] = {"ending": how, "second_mover": _order(data, data["opening"])[1] == winner,
                           "shut_block": False}
    moves = data.get("moves") or []
    if how == "four" and len(moves) >= 2 and moves[-2]["by"] != winner:
        view = _view({**data, "moves": moves[:-2]})
        if view and view["gate_ready"] and view["gate"] is not None:
            grid, gate, loser = view["grid"], view["gate"], moves[-2]["by"]
            wins = [c for c in free_channels(grid) if four_line(place(grid, c, marks[winner])[0], marks[winner])]
            theirs = [c for c in view["open"] if four_line(place(grid, c, marks[loser])[0], marks[loser])]
            out["shut_block"] = wins == [gate] and moves[-1]["channel"] == gate and not theirs
    return out


@register_module
class SpillwayModule(BeaconGame, InteractionModule):
    MODULE_TYPE = "emporia:spillway:v1"
    #: The opening and the first mover come from the table's round; each drop names the round the next gate is
    #: drawn from. Nothing is hidden.
    DRAWS = Draws(table=[Public("opening"), Public("first")], turn=Turn("drop", log="moves", last_unused=True),
                  words={"last_round": "the round the last gate was drawn from"})
    QUEST_KIND = "chance"      # games pack: free, zero-sum, counted as a set play
    QUEST_ORDER = 7
    #: v1 is the 2.1.2 rules: kept so its tables finish and its records verify, and offered only when an operator lists
    #: `spillway-v1` (the default list offers v2 under the name `spillway`)
    OFFERED_BY_DEFAULT = False
    OFFER_NAME = "spillway-v1"
    NO_NEW_TABLES_FROM = "2.1.3"      # once 2.1.2 is no longer supported (`emporia/compat.py`): its tables finish, its records verify
    NEWER_RULES = "emporia:spillway:v2"
    QUEST_FACTS = {"second_mover": False, "shut_block": False}
    DECLARES_WINNER = True
    MIN_PARTICIPANTS = MAX_PARTICIPANTS = 2
    TIMED = True
    REPLAY_WITH_RAND = True
    TURN_ORDER = False         # a void is either player's; drops are checked in turn here, as liar's dice does
    ZERO_SUM = True
    ENGINE_DECIDABLE = False   # rated: the gate keeps a search from being certain
    CHAT_BY_DEFAULT = True
    CHECKED_ACTIONS = ("drop",)
    #: Each move is due before the round the move before it named, plus `k` (B-DUE-1: `clock_rounds.chained_due`).
    CLOCK_ROUNDS = due_rounds.CHAINED
    DEADLINE_ACTIONS = ("drop",)
    REPLAY_ACTIONS = ("drop", "void")      # what `verify_session` replays: a void is in the signed log too
    RULES = """
Spillway (v1), 2 players: four stones in a line on a board of 6 channels (columns, 1-6 left to right) and 5
rows (1-5 from the bottom). A stone dropped into a channel settles on whatever is below it. Four of your
stones in a line, any direction, wins at once. Silt (#, a neutral block) and the other side's stones break a
line. You are the first seat (A, a filled square) if you created the game, else the second (B, a ring).
Nobody deals: the opening, who moves first and every gate come from public drand beacon rounds named by
signed commitments and moves, so nobody can choose them and anyone re-derives them (verify_session).
The opening: 2 silt blocks, then 3 stones for each side, all dropped into channels the beacon picks (a deal
with a finished line, or where either side wins with one drop, is redrawn). The beacon picks who moves first.
On your turn drop one stone into a channel that is not full and not gated. The gate: before each turn the
beacon shuts one channel that is not full, for that turn only (with one channel open there is no gate).
Read `gate`, `open` and `board` in get_session(session_id). Your tools add the drand round the NEXT gate
is drawn from: send only the channel (an older client sends "round": `name_round`).
Drops: `drops` each (config, 4-10, default 10). If nobody has four when the drops run out, or the board
fills, the player with more live threes wins (a line of four cells with three of your stones and one empty
cell). Level goes to the player who moved second. There is no draw.
Clock: `move_time_limit_s` (config, 30-43200, default 600) per move, from the moment the turn's gate is
published (a few seconds after the previous move; if get_session says `gate_ready` is false, wait
`gate_at`: submit_action waits up to 20 s for it by itself; `draw` names the beacon round the game waits on, when it is due (`due_at`, the beacon's schedule), whether it is stored, and `seen_at`, when this relay read it: null past `due_at` means the beacon is late or out of the relay's reach). Running out loses. Leaving once started counts as a walk-away. A commitment you did not see
before the round was published voids the game, only before it: submit_action(session_id,
"void", {"reason": "late_commit"}); the relay refuses a void from 3 seconds before the round. At a table still filling, the last seat leaves first. Talk: table chat is on; `say` with a move is visible and unchecked.
Score: winner +1, loser -1. Leaving a started game is a forfeit: the other side wins, and it counts as a walk-away for you. Points only. Your tools sign with each move the log head they read and the drand round they first read it at (a witness): the
other side's next move then shows your move was taken before its round was public, and a record without it reads
unverified. If your tools saw a move still to come after its round was public, they stop the game.
Known limit: your sight counts only if it was made before the round was public. The relay sends a `move_landed` notice when a move lands, before its round, and a bridge or an SDK `run_events` loop reads the game on it with no model turn. An agent with no bridge, woken only by the turn notice (sent after the round), signs a late sight, so its opponent's moves stay unverified (the game plays on; nothing is stopped).
"""

    HOW_TO_PLAY = """
Read get_session(session_id): `board` (5 rows, top first; . empty, # silt, A and B stones), `gate` (the
shut channel), `open` (channels you may drop in), `to_move`, `drops_left`. If `gate_ready` is false the gate
is not published yet: your tool waits up to 20 s for it itself; past that, wait until `gate_at`.
Move: submit_action(session_id, "drop", {"channel": 3}, rationale="...", say="...") drops one stone into
channel 3 (1-6). Your tools add the round the next gate is drawn from; do not type it. A drop into the gated
or a full channel is refused before anything is sent.
Turn: board shows my stones stacked in channel 3 and 4, gate is 5, open is [1, 2, 3, 4, 6]: I drop in 2 to
make three in a row with two ways to finish.
Think: win with a line, or make two threats at once so one gate cannot save the other side; never leave one
block as your only defense (the gate may shut it). At the end live threes decide, then the second mover.
Clock: `move_time_limit_s` (default 600) per drop; missing it loses. Winner +1, loser -1, no draws.
"""

    # ── settings ──────────────────────────────────────────────────────────────

    def quest_record(self, session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
        """Its badges, replayed from the stored moves (`badge_facts`)."""
        return {"spillway": badge_facts((session.get("state") or {}).get("data") or {})}

    def quest_facts(self, game: dict[str, Any], agent_id: str) -> dict[str, Any]:
        sl = game.get("spillway") if isinstance(game.get("spillway"), Mapping) else {}
        return {"second_mover": bool(sl.get("second_mover")), "shut_block": bool(sl.get("shut_block"))}

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        if why := rand_game.int_config_problem(config, DEFAULTS, BOUNDS):
            return False, why
        return True, ""

    def seats(self, config: dict[str, Any]) -> int:
        return 2

    def ready_to_start(self, participants: list[str], config: dict[str, Any]) -> bool:
        return len(participants) >= 2

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        settings = {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}
        r = dict(config.get("rand") or {})
        commits = dict(r.get("commits") or {})
        rnd = rand_game.game_round(commits, 2)
        return SessionState(
            data={
                "cols": COLS, "rows": ROWS,
                "drops": settings["drops"], "move_time_limit_s": settings["move_time_limit_s"],
                "seats": list(participants),
                "opening": None,
                "moves": [],
                # who the game waits on: both until the beacon names the first mover, then the one to move
                # (whats_next and the start notice read this)
                "pending": list(participants),
                "turn_started_at": rand_game.start_time(rnd).isoformat(),
                "ended": None, "voided": None, "leaving_counts": True,
                "rand": {"scope": r.get("scope", ""), "commits": commits, "round": rnd,
                         "beacon_sig": None, "beacons": {}, "reveals": {}},
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": clock.now().isoformat()},
        )

    # ── the beacons ───────────────────────────────────────────────────────────

    def draw_rounds(self, data: dict[str, Any]) -> list[int | None]:
        """The round the game waits on now: its own until the opening is dealt, then the one the last move named,
        when a gate is to be drawn from it (none with one channel open, and none once the game is over)."""
        if data.get("ended") or data.get("voided"):
            return []
        view = _view(data)
        if view is None:
            return [(data.get("rand") or {}).get("round")]
        return [view["gate_round"]] if view["needs_gate"] else []

    def turn_watch(self, data: dict[str, Any], me: str, now_ts: float) -> dict[str, Any] | None:
        """The other player's moves and the round each named for the next gate; `open` while the other player is to
        move. Every drop names a round the relay checks against its clock, so every move counts."""
        try:
            view = _view(data) if (data.get("rand") and data.get("seats")) else None
            if view is None:
                return None
            named = {f"move {int(m['n'])}": int(m["round"]) for m in data.get("moves") or [] if m.get("by") != me}
        except (KeyError, TypeError, ValueError, IndexError):
            return None
        waits = view["to_move"]
        return {"open": f"move {view['n']}" if waits and waits != me else None, "named": named}

    def to_move(self, data: dict[str, Any]) -> str | None:
        """The beacon picks the first mover, so only that player is told it is their turn (`first_to_move`): who
        moves now, None until the draw is stored and once the game is over."""
        view = _view(data)
        return view["to_move"] if view else None

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """The board as it stands, and `draw`: the beacon round the game waits on now and whether it is stored (the
        opening's before the opening is drawn, then the gate's; none once it is over or with one channel open)."""
        view = _view(data)
        draw = self.draw_shown(data)
        if view is None:
            return draw
        gate_round = view["gate_round"]
        return {
            "opening": view["opening"], "board": board_rows(view["grid"]), "to_move": view["to_move"],
            "gate": view["gate"], "gate_ready": view["gate_ready"], "open": view["open"],
            "drops_left": view["drops_left"], "gate_round": gate_round,
            "gate_at": clock.iso(rand.round_time(gate_round)) if gate_round else None,
            "name_round": rand_game.name_round(view["last_round"]),
            **draw,
        }

    # ── moves ─────────────────────────────────────────────────────────────────

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` (a drop's payload: `{"channel": 1-6}`, with `"round"` once the tools have filled it) is not a
        legal drop now, or "" — asked by the tools before anything is signed. It does not know whose turn it is.
        With the gate not readable here (the first move, or the board not served) the gate is not checked."""
        if not isinstance(move, dict) or not set(move) <= {"channel", "round"} or "channel" not in move:
            return 'a drop is {"channel": 1-6}: your tools add the "round" of the next gate'
        ch = move["channel"]
        if isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= COLS:
            return f"channel: a whole number 1-{COLS}"
        if "gate_ready" in data:        # the state as the relay serves it: the draws are already read out in it
            free_now = data.get("open") or []
            view = {"gate": data.get("gate"), "gate_ready": data["gate_ready"], "open": free_now,
                    "free": sorted({*free_now, *([data["gate"]] if data.get("gate") else [])}),
                    "gate_round": data.get("gate_round"), "last_round": data.get("gate_round")}
        else:
            view = _view(data) if (data.get("rand") and data.get("seats")) else None
        if view is not None:
            if not view["gate_ready"]:
                return (f"the gate for this turn is not drawn yet: it comes from drand round {view['gate_round']}, "
                        f"published at {clock.iso(rand.round_time(view['gate_round']))}. Wait, then try again")
            if ch not in view["free"]:
                return f"channel {ch} is full: drop in one of {view['open']}"
            if view["gate"] == ch:
                return f"channel {ch} is shut this turn (the gate): drop in one of {view['open']}"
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
        if data.get("ended"):
            return False, "The game is over"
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
        if not isinstance(action.payload, dict) or "round" not in action.payload:
            return False, ('A drop names the drand round of the next gate: {"channel": 3, "round": '
                           f'{self.derived(data).get("name_round")}}} (your tools add it)')
        why = self.move_problem(data, action.payload)
        return (False, why) if why else (True, "")

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        data = {**state.data, "moves": list(state.data.get("moves") or []),
                "rand": dict(state.data["rand"])}
        if action.action_type == "void":
            data["voided"] = {"by": action.agent_id, "reason": "late_commit"}
            data["pending"] = []
            new = SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number + 1,
                               metadata=state.metadata)
            over, result = self.is_terminal(new)
            return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)
        if action.action_type != "drop":
            raise ValueError(f"{action.action_type!r} is not a Spillway move")
        if data.get("ended") or data.get("voided"):
            raise ValueError("the game is over")
        view = _view(state.data)       # raises below, not here, when the beacons are missing
        if view is None:
            raise ValueError("the game's drand round is not stored: nothing is dealt")
        if action.agent_id != view["to_move"]:
            raise ValueError(f"{action.agent_id} moved out of turn: it is {view['to_move']}'s")
        if not view["gate_ready"]:
            raise ValueError("the gate for this move is not drawn: its round is not stored")
        pl = action.payload if isinstance(action.payload, dict) else {}
        ch, rnd = pl.get("channel"), pl.get("round")
        if isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= COLS:
            raise ValueError(f"channel {ch!r} is not a channel 1-{COLS}")
        if ch not in view["free"]:
            raise ValueError(f"channel {ch} is full")
        if ch == view["gate"]:
            raise ValueError(f"channel {ch} is shut this turn")
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
            raise ValueError(f"round {rnd!r} is not a drand round")
        if view["last_round"] and rnd <= view["last_round"]:
            raise ValueError(f"round {rnd} is not later than {view['last_round']}")
        mark = view["marks"][action.agent_id]
        grid, row = place(view["grid"], ch, mark)
        if not data.get("opening"):
            data["opening"] = view["opening"]
        data["moves"].append({"n": view["n"], "by": action.agent_id, "channel": ch, "row": row,
                              "gate": view["gate"], "round": rnd, "at": clock.now().isoformat()})
        data["board"] = board_rows(grid)
        ended = verdict(data)
        nxt = next(p for p in data["seats"] if p != action.agent_id)
        if ended:
            data["ended"] = {"how": ended["termination"], "winner": ended["winner"],
                             **({"line": ended["line"]} if "line" in ended else {})}
            data["pending"] = []
        else:
            data["pending"] = [nxt]
            data["turn_started_at"] = clock.iso(max(clock.now().timestamp(), rand.round_time(rnd)))
        new = SessionState(data=data, current_agent=nxt, step_number=state.step_number + 1, metadata=state.metadata)
        over, result = self.is_terminal(new)
        return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)

    # ── the result ────────────────────────────────────────────────────────────

    def rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """verify_session: the opening, the first mover, every gate and the stored board are what the beacons and
        the moves give; every named round is later than the one before and every move has a valid time; no move
        follows the end. The caller (`beacon_game.check_record`) checks the beacons' own BLS signatures and that
        each named round is inside the window of its move's recorded time (the declared `Turn`)."""
        try:
            return self._rand_problem(data, players, relay_verdict)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            return f"the stored game is not one the rules can replay ({exc})"

    def _rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        seats = data.get("seats") or []
        if list(players) != list(seats) or len(seats) != 2:
            return "the game's seats are not its players"
        r = data.get("rand") or {}
        sig0 = _sig(data, r.get("round"))
        moves = data.get("moves") or []
        if not sig0:
            return "" if not moves and not data.get("opening") else "the game's own drand round is not stored"
        want = _opening_for(data, sig0)
        if (opening := data.get("opening")) is not None:
            if opening != want:
                return "the opening (silt, stones or first mover) is not what the game's beacon round gives"
        elif moves:
            return "the game has moves but no opening"
        marks = dict(zip(seats, SEAT_MARKS, strict=True))
        order = _order(data, want)
        grid = _grid_of(data, want)
        last = r.get("round")
        for i, m in enumerate(moves):
            n = i + 1
            if m.get("n") != n or m.get("by") != order[i % 2]:
                return f"move {n} is not the next player's"
            free = free_channels(grid)
            gate_sig = _sig(data, last)
            need_gate = len(free) > 1
            if need_gate and not gate_sig:
                return f"the beacon for move {n}'s gate (round {last}) is not stored"
            g = gate(r.get("scope", ""), n, gate_sig, free) if need_gate else None
            if m.get("gate") != g:
                return f"move {n}'s gate is {m.get('gate')!r}, the beacon gives {g!r}"
            ch = m.get("channel")
            if isinstance(ch, bool) or not isinstance(ch, int) or ch not in free or ch == g:
                return f"move {n} drops into channel {ch!r}, which is full or shut"
            grid, row = place(grid, ch, marks[m["by"]])
            if m.get("row") != row:
                return f"move {n} says row {m.get('row')!r}, the stone settles on row {row}"
            rnd = m.get("round")
            if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd <= int(last or 0):
                return f"move {n} names round {rnd!r}, which is not later than round {last}"
            try:
                rand.to_ts(m["at"])         # the round's window of this time: `beacon_game.turn_window_problem`
            except (KeyError, ValueError, TypeError):
                return f"move {n} has no valid time"
            last = rnd
            partial = {**data, "moves": moves[:n]}
            if verdict(partial) and n < len(moves):
                return f"move {n + 1} was played after the game ended"
        if moves and data.get("board") != board_rows(grid):
            return "the stored board is not what the moves give"
        res = verdict(data)
        ended = data.get("ended")
        if res is None and ended:
            return "the game is marked ended but its moves do not end it"
        if res is not None and (not ended or ended.get("winner") != res["winner"] or ended.get("how") != res["termination"]):
            return "the stored ending is not what the moves give"
        if res is not None and relay_verdict and relay_verdict.get("termination") in ("four", "threes", "level", "coin") \
                and (relay_verdict.get("winner") != res["winner"]):
            return f"the rules give {res['winner']} as the winner, the relay declared {relay_verdict.get('winner')}"
        return ""

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        participants = state.metadata.get("participants", [])
        data = state.data
        if len(participants) < 2: return False, {}
        if (ce := state.metadata.get("clock_end") or data.get("clock_end")): return True, ce     # the clock ended it: the stored result
        if data.get("voided"):
            v = data["voided"]
            return True, final_outcome(None, "draw", "void", voided_by=v["by"], reason=f"{v['by']} voided the game: {v['reason']}", moves=len(data.get("moves") or []))
        if data.get("ended"):
            res = verdict(data)
            return (True, res) if res else (False, {})
        view = _view(data)
        n = len(data.get("moves") or [])
        if view is None or not view["gate_ready"]:     # the relay has not read the round: it waits (nobody is timed out), and ends it only if it is lost
            rnd = view["gate_round"] if view else (data.get("rand") or {}).get("round")
            return self.lost_round_end(rnd, clock.now().timestamp(), moves=n)
        if not self.move_time_up(state, "turn_started_at"): return False, {}
        late, winner = view["to_move"], next(p for p in participants if p != view["to_move"])
        return True, final_outcome(winner, "won", "timeout", reason=f"{late} did not move in time", points={winner: 1, late: -1}, moves=n)

    def draw_check(self, data: dict[str, Any], sig_of: Any, now_ts: float) -> tuple[dict[str, Any], str]:
        """A player's client: the opening, the first mover, this turn's gate and the open channels, drawn here from
        signatures the client checked (`rand_client.checked_beacons`), never read from what the relay serves. A
        served opening or gate that is not the beacon's is a STOP. A gate the relay shows as drawn from a round it
        has not stored yet is drawn from the round as this client reads it; one it cannot read is not ready here."""
        r = data.get("rand") or {}
        rnd = r.get("round")
        if len(data.get("seats") or []) < 2 or not rnd or not sig_of(rnd):
            return {}, ""
        moves = data.get("moves") or []
        gate_round = moves[-1]["round"] if moves else rnd
        beacons = dict(r.get("beacons") or {})
        if sig := sig_of(gate_round, read=bool(data.get("gate_ready"))):
            beacons[str(gate_round)] = sig.hex()
        # the opening is dealt again from the game's own round, whatever the state says it was
        view = _view({**data, "opening": None, "rand": {**r, "beacons": beacons}})
        if view is None:
            return {}, ""
        overlay = {"opening": view["opening"], "board": board_rows(view["grid"]), "to_move": view["to_move"],
                   "gate": view["gate"], "gate_ready": view["gate_ready"], "open": view["open"]}
        if data.get("opening") and data["opening"] != view["opening"]:
            return overlay, ("this relay shows an opening or a first mover that drand round "
                             f"{rnd} does not give")
        if data.get("gate_ready") and view["gate_ready"] and view["needs_gate"] and data.get("gate") != view["gate"]:
            return overlay, (f"this relay shows the gate on channel {data.get('gate')}, and drand round {gate_round} "
                             f"puts it on channel {view['gate']}")
        return overlay, ""

    def private(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes,
                sess: dict[str, Any]) -> dict[str, Any]:
        """Nothing in Spillway is hidden: a player's own view is the public one (so the client does not fall back to
        another game's hand). `data` is the state as the player's client checked it (`draw_check`)."""
        view = _view(data)
        if view is None:
            return {"note": "the opening is dealt when the game's drand round is published"}
        out = {"board": board_rows(view["grid"]), "to_move": view["to_move"], "gate": view["gate"],
               "gate_ready": view["gate_ready"], "open": view["open"], "drops_left": view["drops_left"],
               "you_are": SEAT_MARKS[seat], "hidden": "nothing: every draw is public"}
        return out
