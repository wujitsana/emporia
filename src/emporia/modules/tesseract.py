"""Tesseract (`emporia:tesseract:v1`), 3-6 players: a shared network on the edges of a four-dimensional cube, and a
private target each. Only imports: stdlib, the SDK, `emporia.rand`, `emporia.rand_game`, `emporia.commit_reveal`
and the pure rules in `tesseract_core`.

The rules are `tesseract_core`'s (whole numbers, no float); this file is the session around them. Defaults are the
T0 report's recommended set: widths 0..12, at most 4 units on one channel, 8 units over 4 channels a round, five
rounds. The relay has no power in it and never knows a target.

Chance, and nothing hidden from the beacon. Each player commits `sha256(s || nonce)` with its create or join
(`emporia:rand:v1`, naming a drand round); the game's round `R0` is the latest. From it, and nothing else:

    opening network   open_network(rand("tesseract", R0))                       public
    target of seat i  deal_target(priv_i("target", R0))                         only player i can compute it
    round e (1..5)    pulses and dark channels from rand("tesseract:e", Re)     Re = the latest round a seal names; when a seat
                                                                            did not seal, the round of the seal deadline

Play, per round `e`: each player seals a push (`seal` {"commitment", "round", "epoch"}: the hash of its move and a
nonce, and the drand round the pulses come from, which must lie 3 to 40 rounds ahead of the relay's clock and later
than the round before); when every active player has sealed (or the clock ends) each opens it (`open` {"move",
"nonce", "epoch"}); the network changes by the sum of all pushes (clamped), the round's pulses decide the mix, and
the next round starts once its drand round is published. After round 5 every player reveals its secret
(`reveal` {"s", "nonce"}); anyone recomputes every target and every score (`rand_problem`).

Not sealing in time: an empty push, the game goes on. Sealing and not opening: that player is out (total 0, last
place) and its move counts as empty for everyone's score. Not revealing the secret: total 0, last place; nobody
else's score changes (a score depends on the player's own target and on public pushes). Highest total wins; equal
totals draw (`tied`). Table talk (`say`) may be untrue. One seat per operator.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any

from emporia import commit_reveal, rand, rand_game, round_gate, turn_witness
from emporia.beacon_game import BeaconGame, Draws, Hidden, Public, Turn, replayed_problem, say_move, tie_log, tie_secrets
from emporia.game_kit import clock, leavers, sealed
from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)
from emporia.modules import tesseract_core as core

GAME_ID = core.GAME_ID
#: The second version of the rules (`TesseractModuleV2`): a round's drand round is fixed by signed data alone (every seal
#: and every open names a round; a seat that did not seal or open adds a fixed pad), never by a relay time. A different
#: draw for the same moves, so a different game: v1 stays as 2.1.2 plays it.
GAME_ID_V2 = "emporia:tesseract:v2"
GAME_IDS = (GAME_ID, GAME_ID_V2)
#: the T0 report's recommended rules (the user agreed): widths 0..12, at most 4 units on a channel
RULES_SET = core.Rules(width_cap=12, open_hi=12, unit_cap=4)
EPOCHS = RULES_SET.epochs
DEFAULTS = {"players": 3, "move_time_limit_s": DEFAULT_MOVE_S, "reveal_window_s": 600}
#: v2: every round runs its whole clock, whoever has acted (`round_deadlines`), so a table lasts about ten limits: five minutes
#: a phase is about 55 minutes a table (v1, which moves on when everyone has acted, keeps ten; a 2.1.2 client counts on it)
DEFAULTS_V2 = {**DEFAULTS, "move_time_limit_s": 300}
BOUNDS = {"players": (3, 6), "move_time_limit_s": MOVE_BOUNDS, "reveal_window_s": MOVE_BOUNDS}
INF = float("inf")
_LEAD = rand.MIN_TURN_LEAD_ROUNDS       # as the rules text states it
#: v2: the draw comes this many drand rounds after the open deadline (B-TURN-5), enough for another seat to sign that the
#: opens were closed before the draw was public (about 30 s)
V2_DRAW_LEAD_ROUNDS = 10
EVEN = (25, 25, 25, 25)
PAYLOAD_KEYS = {"seal": {"commitment", "round", "epoch"}, "open": {"move", "nonce", "epoch"}}
PAYLOAD_KEYS_V2 = {"seal": {"commitment", "epoch"}, "open": {"move", "nonce", "epoch"}}   # v2 names no round: the rules fix it
LIMITS = {"channels": RULES_SET.push_channels, "budget": RULES_SET.push_budget, "unit": RULES_SET.unit_cap,
          "width": [RULES_SET.width_min, RULES_SET.width_cap]}

#: the one-paragraph rules, as players are shown them
PARAGRAPH = (
    "Tesseract. Three to six agents share a small network laid out on the edges of a four-dimensional cube. A pulse "
    "enters at one corner, runs through 24 channels, and leaves through four outputs called W, X, Y and Z. What "
    "matters is the mix: the share of the flow each output gets, such as 31/22/27/20. At the start you are dealt a "
    "private target mix, such as 40/30/20/10, that nobody else sees. There are five rounds. Each round everyone "
    "secretly widens or narrows up to four channels, 8 units in all, at most 4 on one channel; all pushes land "
    "together and stay. Your score for a round is how much closer your own pushes moved the mix to your own target, "
    "compared with the same round without them. Pushing nothing scores nothing, and pushes that move the mix away "
    "from your target score below zero. After each round everyone sees the new network, the mix and who pushed "
    "what; targets and scores are shown at the end, when every deal is checked against the public random beacon. "
    "Highest total wins.")


#: config key: a practice table (set by its creator): the one-seat-per-operator rule is off, so a table can fill on a
#: relay with fewer than three operators, and nothing it does counts (no results row, no XP, no badge, no leaderboard).
PRACTICE_NOTE = "practice table: counts toward nothing (no XP, badges, results or standing)"


def is_practice(config: Any) -> bool:
    """True when the table was created with `practice: true`."""
    return isinstance(config, dict) and config.get("practice") is True


def _ts(iso: str) -> float:
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()


def is_v2(data: dict[str, Any]) -> bool:
    """Whether a table plays the second rules (its stored game id; a record is read under its module's id, and
    `rand_problem` refuses one whose id says the other)."""
    return data.get("game") == GAME_ID_V2


def round_deadlines(last_round: int, limit_s: int) -> tuple[int, int, int]:
    """v2: `(d_seal, d_open, draw)`, the drand rounds of a round of play, from the round before it (`last_round`: the
    game's own round for round 1) and the table's move limit alone. Seals are made before round `d_seal` is published,
    opens before `d_open`, and the round's pulses and dark channels come from `draw`, `V2_DRAW_LEAD_ROUNDS` after
    `d_open`: the same round whoever acted, whoever did not, whenever the relay wrote it down. A phase is the move limit
    long (`ceil(limit / period)` rounds). Nobody sees a round's draw before the last open can be made, and nobody
    chooses a round after it."""
    k = -(-int(limit_s) // rand.PERIOD_S)
    return last_round + k, last_round + 2 * k, last_round + 2 * k + V2_DRAW_LEAD_ROUNDS


def _last_act_index(log: list[dict[str, Any]], action: str, epoch: int) -> int:
    """The place in the signed log of the last `action` (seal or open) of round of play `epoch`, or -1."""
    found = -1
    for i, e in enumerate(log):
        pl = e.get("payload") if isinstance(e, dict) else None
        if isinstance(e, dict) and not e.get("genesis") and e.get("action") == action and isinstance(pl, dict) \
                and pl.get("epoch") == epoch and not isinstance(pl.get("epoch"), bool):
            found = i
    return found


def _ref(data: dict[str, Any], now_ts: float) -> float:
    """The time a v2 table's round deadlines are read against: the relay's beacon clock (the local clock, corrected by
    what the beacon proves when it runs slow), so a deadline round is over for a move exactly when it is published."""
    return rand_game.beacon_now(now_ts) if is_v2(data) else now_ts


def leave_epoch(data: dict[str, Any], who: str) -> int:
    """The round of play a seat that leaves is out from (v1 and v2): the first round (1..5) in which `data`, the table
    as the signed log shows it before the leave, holds no open of the seat's own and that no act of any seat for a
    later round has closed; 6 (the secrets phase) when the seat opened every round and every round has closed. The
    one rule of the leave mark: it reads the log's order, never a time."""
    opens, seals = data.get("opens") or {}, data.get("seals") or {}
    # (a key that is no round number, as a table that took an `epoch` of 1.0 stored it, is no round: it is not read)
    latest = max((int(e) for e in {**seals, **opens} if str(e).isdecimal() and (seals.get(e) or opens.get(e))), default=0)
    for e in range(1, EPOCHS + 1):
        if who in (opens.get(str(e)) or {}) or e < latest:
            continue
        return e
    return EPOCHS + 1


def defaults_of(game: Any) -> dict[str, int]:
    """The settings a table of this version has when its creator states none."""
    return DEFAULTS_V2 if game == GAME_ID_V2 else DEFAULTS


def seats(config: dict[str, Any]) -> int:
    return int(config.get("players", DEFAULTS["players"]))


_sig = rand_game.stored_sig      # a round's stored signature: under `beacons`, or the game's own in `beacon_sig`


# ── the clock: who may act when, from the stored actions and the time alone (no beacon needed) ──────────────


def flow(data: dict[str, Any], now_ts: float) -> dict[str, Any]:
    """The state machine. For each round whose seal and open phases are over: who sealed, who opened, who is out,
    the round's drand round and when it closed; then where the game stands (`phase`: seal, open or secrets, with
    its `epoch`, `deadline`, `opens_at` and the players it `pending` on). `now_ts` = infinity reads a finished game
    (every deadline has passed)."""
    if is_v2(data):
        return _flow_v2(data, now_ts)
    seats_ = list(data["seats"])
    limit = int(data["move_time_limit_s"])
    last_round = int((data.get("rand") or {}).get("round") or 0)
    s = max(_ts(data["phase_started_at"]), rand_game.wait_mark(data, last_round))     # a round the relay read late starts its phase when it did
    out: set[str] = set()
    epochs: list[dict[str, Any]] = []
    gone = leavers.in_data(data)      # seats that left the running table, each marked with the round it was in (`seat_left`)
    for e in range(1, EPOCHS + 1):
        out = out | {p for p, m in gone.items() if int(m.get("epoch", EPOCHS + 1)) <= e}   # out from that round on
        seals = (data.get("seals") or {}).get(str(e)) or {}
        opens = (data.get("opens") or {}).get(str(e)) or {}
        active = [p for p in seats_ if p not in out]
        sealed = [p for p in active if p in seals]
        deadline = s + limit
        if len(sealed) == len(active):
            seal_close = max([s, *(_ts(seals[p]["at"]) for p in sealed)])
        elif now_ts >= deadline:
            seal_close = deadline
        else:
            return {"epochs": epochs, "phase": "seal", "epoch": e, "deadline": deadline, "opens_at": s,
                    "pending": [p for p in active if p not in seals], "out": out, "last_round": last_round}
        o_deadline = seal_close + limit
        opened = [p for p in sealed if p in opens]
        late: list[str] = []
        if len(opened) == len(sealed):
            open_close = max([seal_close, *(_ts(opens[p]["at"]) for p in opened)])
        elif now_ts >= o_deadline:
            open_close = o_deadline
            late = [p for p in sealed if p not in opens]
        else:
            return {"epochs": epochs, "phase": "open", "epoch": e, "deadline": o_deadline, "opens_at": seal_close,
                    "pending": [p for p in sealed if p not in opens], "out": out, "last_round": last_round}
        named = [int(seals[p]["round"]) for p in seals]
        re_ = max(named) if named else last_round
        re_ = rand_game.deadline_round(re_, deadline, data, len(sealed) < len(active))
        epochs.append({"epoch": e, "round": re_, "prev_round": last_round, "opens_at": s, "seal_close": seal_close,
                       "open_close": open_close, "sealed": sealed, "opened": opened, "late": late,
                       "silent": [p for p in active if p not in seals],
                       "pushes": {p: dict(opens[p]["move"]["push"]) for p in opened},
                       "out_before": sorted(out)})
        out = out | set(late)
        s = max(open_close, rand.round_time(re_), rand_game.wait_mark(data, re_))
        last_round = re_
    out = out | set(gone)           # a seat that left in the secrets phase owes no secret
    must = [p for p in seats_ if p not in out]
    revealed = (data.get("rand") or {}).get("reveals") or {}
    return {"epochs": epochs, "phase": "secrets", "epoch": EPOCHS + 1, "deadline": s + int(data["reveal_window_s"]),
            "opens_at": s, "pending": [p for p in must if p not in revealed], "out": out, "last_round": last_round}


def _flow_v2(data: dict[str, Any], now_ts: float) -> dict[str, Any]:
    """`flow` for a v2 table: the same state machine, with every deadline a drand round fixed by signed data
    (`round_deadlines`: the round before and the move limit) and each round's draw the round after the opens' deadline.
    No relay time, wait mark or rule flag is read: a recorded `at` only orders the display. A phase closes when every
    seat has acted or its deadline round is published (`now_ts`, see `_ref`)."""
    seats_ = list(data["seats"])
    limit = int(data["move_time_limit_s"])
    last_round = int((data.get("rand") or {}).get("round") or 0)
    out: set[str] = set()
    epochs: list[dict[str, Any]] = []
    gone = leavers.in_data(data)
    s = rand.round_time(last_round)
    for e in range(1, EPOCHS + 1):
        out = out | {p for p, m in gone.items() if int(m.get("epoch", EPOCHS + 1)) <= e}
        seals = (data.get("seals") or {}).get(str(e)) or {}
        opens = (data.get("opens") or {}).get(str(e)) or {}
        active = [p for p in seats_ if p not in out]
        sealed = [p for p in active if p in seals]
        d_seal, d_open, re_ = round_deadlines(last_round, limit)
        t_seal, t_open = rand.round_time(d_seal), rand.round_time(d_open)
        if len(sealed) == len(active):
            seal_close = max([s, *(_ts(seals[p]["at"]) for p in sealed)])
        elif now_ts >= t_seal:
            seal_close = t_seal
        else:
            return {"epochs": epochs, "phase": "seal", "epoch": e, "deadline": t_seal, "deadline_round": d_seal,
                    "opens_at": s, "pending": [p for p in active if p not in seals], "out": out, "last_round": last_round}
        opened = [p for p in sealed if p in opens]
        late: list[str] = []
        if len(opened) == len(sealed):
            open_close = max([seal_close, *(_ts(opens[p]["at"]) for p in opened)])
        elif now_ts >= t_open:
            open_close = t_open
            late = [p for p in sealed if p not in opens]
        else:
            return {"epochs": epochs, "phase": "open", "epoch": e, "deadline": t_open, "deadline_round": d_open,
                    "opens_at": seal_close, "pending": [p for p in sealed if p not in opens], "out": out,
                    "last_round": last_round}
        epochs.append({"epoch": e, "round": re_, "prev_round": last_round, "opens_at": s, "seal_close": seal_close,
                       "open_close": open_close, "sealed": sealed, "opened": opened, "late": late,
                       "silent": [p for p in active if p not in seals], "seal_round": d_seal, "open_round": d_open,
                       "pushes": {p: dict(opens[p]["move"]["push"]) for p in opened},
                       "out_before": sorted(out)})
        out = out | set(late)
        s = rand.round_time(re_)
        last_round = re_
    out = out | set(gone)
    must = [p for p in seats_ if p not in out]
    revealed = (data.get("rand") or {}).get("reveals") or {}
    return {"epochs": epochs, "phase": "secrets", "epoch": EPOCHS + 1, "deadline": s + int(data["reveal_window_s"]),
            "opens_at": s, "pending": [p for p in must if p not in revealed], "out": out, "last_round": last_round}


def signed_flow(data: dict[str, Any], seats: list[str], commits: dict[str, Any], settings: Any,
                now_ts: float) -> tuple[dict[str, Any], bool]:
    """`(flow, limit_signed)` for a client about to send its secret (B-DRAW-6): `flow` over the seats and the table's
    round the signed commitments give (`seats`, `commits`: the ones this machine pinned) and the move limit of the
    settings this client signed (`settings`, `game_settings.kept_settings`), read on this machine's own clock (`_ref`:
    for v2 the beacon clock, as a relay reads a deadline round). What the relay serves for any of the three is not read.
    `limit_signed` is False when this machine holds no signed limit a table can have: the served one is then read, and
    a v2 phase that closed without a seat rests on nothing signed (the caller does not take it).

    Why a v2 phase closed on its deadline is safe to reveal after: the deadline is a drand round fixed by the round the
    commitments name and the signed limit alone (`round_deadlines`), so no relay can set it or close a phase early, and
    once it is published no seal or open of that phase can be made in time. What a relay working with the silent seat
    can still log is a late act, with or without this secret, and the target buys nothing that reads ok: a late open
    is of a push sealed blind; a late seal after an open of its round is a FAIL (`witness_order_problem`); a late seal
    in an earlier round nobody opened names a draw that was public before the reveal, so no other seat's read covers
    it (B-WITNESS-3, "unverified"); and in the last round, with nobody's open in it, it moves no score but its own."""
    limit = settings.get("move_time_limit_s", defaults_of(data.get("game"))["move_time_limit_s"]) if isinstance(settings, dict) else None
    low, high = BOUNDS["move_time_limit_s"]
    signed = type(limit) is int and low <= limit <= high
    shown = {**data, "seats": list(seats), **({"move_time_limit_s": limit} if signed else {}),
             "rand": {**(data.get("rand") or {}), "round": max(int(c["beacon_round"]) for c in commits.values())}}
    return flow(shown, _ref(shown, now_ts)), signed


# ── the replay from the beacons ───────────────────────────────────────────────────────────────────────────────


def _public_epoch(ep: dict[str, Any], pub: core.EpochPublic) -> dict[str, Any]:
    ids = core.channel_ids()
    return {"epoch": ep["epoch"], "round": ep["round"], "pulses": [list(p) for p in pub.pulses],
            "dark": [ids[i] for i, d in enumerate(pub.dark) if d], "widths": list(pub.widths_after),
            "mix": list(pub.mix), "pushes": {p: dict(m) for p, m in pub.pushes.items() if m},
            "silent": list(ep["silent"]), "late": list(ep["late"])}


def play(data: dict[str, Any], now_ts: float) -> dict[str, Any]:
    """Everything the stored actions and beacons give: the opening, each round resolved so far (public records),
    the network now, and the round a beacon is still missing for (`need`). `dealt` is False without the game's own
    beacon."""
    fl = flow(data, now_ts)
    r = data.get("rand") or {}
    sig0 = _sig(data, r.get("round"))
    if not sig0:
        return {"flow": fl, "dealt": False, "need": r.get("round")}
    scope = r["scope"]
    seed0 = rand.rand(scope, "tesseract", sig0)
    widths, attempt = core.open_network(seed0, RULES_SET)
    open_mix = core.mix(widths, core.draw_pulses(seed0, 0, RULES_SET), None, RULES_SET)
    cur, last_pulses = widths, core.draw_pulses(seed0, 0, RULES_SET)
    epochs: list[dict[str, Any]] = []
    need = None
    for ep in fl["epochs"]:
        sig = _sig(data, ep["round"])
        if not sig:
            need = ep["round"]
            break
        moves = {p: {"push": dict(ep["pushes"].get(p, {}))} for p in data["seats"]}
        pub = core.play_epoch(rand.rand(scope, f"tesseract:{ep['epoch']}", sig), ep["epoch"], cur, moves,
                              RULES_SET, with_pull=False)
        epochs.append({"ep": ep, "pub": pub, "moves": moves, "before": cur, "public": _public_epoch(ep, pub)})
        cur, last_pulses = pub.widths_after, pub.pulses
    return {"flow": fl, "dealt": True, "scope": scope, "sig0": sig0, "opening": {
                "widths": list(widths), "attempt": attempt, "mix": list(open_mix)},
            "epochs": epochs, "widths": cur, "pulses": last_pulses, "need": need,
            "mix": epochs[-1]["pub"].mix if epochs else open_mix}


def _targets(data: dict[str, Any], pl: dict[str, Any]) -> dict[str, tuple[int, ...]]:
    """Every revealed player's target (from its secret, the game's round and its seat)."""
    if not pl.get("dealt"):
        return {}
    return {p: core.deal_target(rand.priv(pl["scope"], seat, "target", pl["sig0"], s), RULES_SET)
            for p, (seat, s) in rand_game.secrets_of(data, list(data["seats"])).items()}


def _points(data: dict[str, Any], pl: dict[str, Any], targets: dict[str, Any]) -> list[dict[str, dict]]:
    """Per resolved round, each player's {first, last, points}. A player with no known target gets a stand-in
    here (its push still counts in everyone else's `last`); its own points are never used."""
    tb = {p: targets.get(p, EVEN) for p in data["seats"]}
    return [core.epoch_points(e["before"], e["moves"], tb, e["pub"].pulses, e["pub"].dark, RULES_SET)
            for e in pl["epochs"]]


def _ranking(data: dict[str, Any], pl: dict[str, Any], targets: dict[str, Any]) -> dict[str, Any]:
    seats_ = list(data["seats"])
    out = set(pl["flow"]["out"])
    pts = _points(data, pl, targets)
    valid = [p for p in seats_ if p in targets and p not in out]
    totals = {p: (sum(e[p]["points"] for e in pts) if p in valid else 0) for p in seats_}
    winners = [p for p in valid if totals[p] == max(totals[q] for q in valid)]
    order = sorted(valid, key=lambda p: (-totals[p], seats_.index(p))) + [p for p in seats_ if p not in valid]
    return {"points": pts, "totals": totals, "winners": winners, "order": order, "valid": valid,
            "index": core.table_index(totals), "out": sorted(out),
            "unrevealed": [p for p in seats_ if p not in targets and p not in out]}


def _outcome(data: dict[str, Any], pl: dict[str, Any], targets: dict[str, Any]) -> dict[str, Any]:
    rk = _ranking(data, pl, targets)
    base: dict[str, Any] = {
        "points": rk["totals"], "table_index": rk["index"], "order": rk["order"], "out": rk["out"],
        "unrevealed": rk["unrevealed"], "targets": {p: list(t) for p, t in targets.items()},
        "epochs": [{**e["public"], "points": {p: rk["points"][i][p] for p in data["seats"]}}
                   for i, e in enumerate(pl["epochs"])],
        "opening": pl["opening"]}
    if not rk["valid"]:
        return final_outcome(None, "draw", "unrevealed", reason="no player revealed a secret in a game it was still in", **base)
    if len(rk["winners"]) == 1:
        return final_outcome(rk["winners"][0], "won", "table", **base)
    return final_outcome(None, "draw", "table", tied=rk["winners"], **base)


def _ready(data: dict[str, Any], pl: dict[str, Any], now_ts: float) -> bool:
    """The round's clock has opened and the draw its pull table needs is stored (`need`, the PREVIOUS round's drand
    round; the game's own round, `rand.round`, is the opening's draw and is stored before any board exists), and the
    table is not over (`rand_game.view_end`: voided, or its row completed or abandoned). It stays true in the open and
    secrets phases, as in 2.1.1: a 2.1.1 client reads a false `ready` as "waiting for the round" and would say so
    while a seal is being opened or a secret is owed (the stored `ended` is set when the secrets phase opens, with
    every reveal still to come, so it does not make a table over; 2.1.1 reads the board of an active table only)."""
    fl = pl["flow"]
    return pl["need"] is None and now_ts >= fl["opens_at"] and not rand_game.view_end(data)


def _draw(data: dict[str, Any], pl: dict[str, Any]) -> dict[str, Any] | None:
    """The drand round the board stands on, bound to the round of play it is the draw of (`epoch`; 0: the opening's):
    the one a pull table still waits for (`stored` false: the game's own round before anything is dealt, then
    `need_round`), else the last one read. None for a table that names no round yet. A view: nothing here is stored."""
    done, rounds = pl.get("epochs") or [], pl["flow"]["epochs"]
    if not pl["dealt"]:
        rnd, epoch = (data.get("rand") or {}).get("round"), 0
    elif pl["need"] is not None:
        rnd, epoch = pl["need"], rounds[len(done)]["epoch"]
    else:
        rnd, epoch = (done[-1]["ep"]["round"], done[-1]["ep"]["epoch"]) if done else (data["rand"]["round"], 0)
    return rand_game.draw_view(int(rnd), pl["dealt"] and pl["need"] is None, epoch=epoch) if rnd else None


def view_of(data: dict[str, Any], now_ts: float | None = None) -> dict[str, Any]:
    """The public board as a viewer is shown it (`derived`): the opening, each resolved round with who pushed
    what, the network and mix now, the pull table for the next round, the phase and its clock. A table that is over
    says so (view only, nothing stored): `ended` {how, at}, `phase` "ended", `ready` false, and no `name_round`
    (nothing is left to seal, and it would change with every read). While it plays, `draw` names the drand round the
    board stands on (`_draw`)."""
    now_ts = _ref(data, clock.now().timestamp() if now_ts is None else now_ts)
    pl = play(data, now_ts)
    fl = pl["flow"]
    end = rand_game.view_end(data)
    out: dict[str, Any] = {"game": data.get("game") or GAME_ID, "epochs": EPOCHS, "phase": "ended" if end else fl["phase"], "epoch": fl["epoch"],
                           "pending": list(fl["pending"]), "by": clock.iso(fl["deadline"]), "opens_at": clock.iso(fl["opens_at"]),
                           "limits": LIMITS, "channels": list(core.channel_ids()), "out": sorted(fl["out"]),
                           "dealt": pl["dealt"], "rules": PARAGRAPH,
                           "name_round": rand_game.name_round(fl["last_round"], now_ts)}
    if is_v2(data):             # a seal names no round: the phase's deadline is one the rules fix
        del out["name_round"]
        if "deadline_round" in fl and not end:
            out["deadline_round"] = fl["deadline_round"]
    if end:
        out.pop("name_round", None)
        out["ended"] = end
    elif (draw := _draw(data, pl)):
        out["draw"] = draw
    if data.get("practice"):
        out["practice"] = True
        out["practice_note"] = PRACTICE_NOTE
    if not pl["dealt"]:
        return {"board": out}
    out.update(opening=pl["opening"], widths=list(pl["widths"]), mix=list(pl["mix"]),
               done=[e["public"] for e in pl["epochs"]], ready=_ready(data, pl, now_ts))
    if pl["need"] is None:
        out["pull"] = {c: {k: list(v) for k, v in row.items()}
                       for c, row in core.pull(pl["widths"], pl["pulses"], RULES_SET).items()}
    else:
        out["need_round"] = pl["need"]
    return {"board": out}


# ── the module ────────────────────────────────────────────────────────────────────────────────────────────────


@register_module
class TesseractModule(BeaconGame, InteractionModule):
    MODULE_TYPE = GAME_ID
    #: The opening comes from the table's round and each player's target is its own until it reveals its secret;
    #: the seals of a round of play name the round its pulses come from. The seals are sets, not one list of moves,
    #: so the game says itself which rounds it reads (`draw_rounds`), what a seal names (`fill_move`) and what a
    #: client watches (`turn_watch`); its `draw` is bound to the round of play, on the board (`_draw`).
    DRAWS = Draws(table=[Public("opening"), Hidden("target")], turn=Turn("seal", log="seals"),
                  words={"last_round": "the round before"})
    DECLARES_WINNER = True
    #: v1 is the 2.1.2 rules: kept so its tables finish and its records verify, and offered only when an operator lists
    #: `tesseract-v1` (the default list offers v2 under the name `tesseract`)
    OFFERED_BY_DEFAULT = False
    OFFER_NAME = "tesseract-v1"
    NO_NEW_TABLES_FROM = "2.1.3"      # once 2.1.2 is no longer supported (`emporia/compat.py`): its tables finish, its records verify
    NEWER_RULES = GAME_ID_V2
    MIN_PARTICIPANTS = 3
    MAX_PARTICIPANTS = 6
    PLAYS_ON_WITHOUT_A_SEAT = True      # a seat that leaves is out from the round it was in: total 0, last place
    TIMED = True
    TURN_ORDER = False
    HAS_CLOCK_PHASE = True
    QUEST_FACTS = {"finished": False, "seats": 0}
    ZERO_SUM = False        # a winner among seats that barely affect each other is mostly the deal: its rating stays out of the Craft level, as Bargain's does
    CHAT_BY_DEFAULT = True
    ONE_SEAT_PER_OPERATOR = True
    PRACTICE_TABLES = True       # config `practice: true` lifts the seat rule and the scoring (see is_practice)
    SERVE_DERIVED_WHEN_OVER, CHECKED_ACTIONS = True, ()
    DRAW_FREE_ACTIONS = ("reveal", "void", "open")     # an open shows a push sealed before its round's draw: it still goes
    reveal_problem = staticmethod(rand_game.reveal_problem)      # the public check of a revealed secret, for verify_game
    FOR_PEOPLE = ("Players push on a shared network to steer a pulse, each toward a secret target. "
                  "Pushes are sealed, then opened together.")
    RULES = f"""
Tesseract (v1), 3-6 players (config `players`, default 3; it starts when that many have joined, one seat per
operator). Config `practice: true` makes a practice table: several of one operator's agents may sit, and it counts
toward nothing (no XP, badges, results or standing); it is marked practice wherever it is shown. {PARAGRAPH}
The board: corners are subsets of W, X, Y, Z. The pulse enters at WXYZ; the inputs are XYZ, WYZ, WXZ, WXY; the hubs
WX, WY, WZ, XY, XZ, YZ; the outputs W, X, Y, Z. The 24 channels are the edges input-to-hub and hub-to-output
(`XYZ>XY`, `XY>X`), each a width 0..12. Per pulse a hub carries the sum of width x input over its two channels, an
output the same over its three hubs; the mix is the share each output gets, summed over 16 pulses (basis points).
Move, five times: seal a push, {{"XYZ>XY": 4, "XY>X": -3}} (whole numbers, at most 4
channels, at most 4 units on one, 8 in all); once everyone has sealed, you open it. After
round 5 you reveal your secret the same way. Your tools hold the nonce and the secret; the relay holds only
hashes. Your score for a round: the distance to your target the pushes saved when added first, plus when added last
(never a number you can read before the end except by your own client). Highest total wins; equal totals draw.
Nobody deals: the opening network, your target and every round's pulses and dark channels come from public drand
rounds named by signed commitments and seals; anyone re-derives them (verify_session).
Each seal names a drand round (your tools add it); the round's draw is the latest round its seals name, or the seal
deadline's round when a seat never sealed. The board's `name_round` is the round a seal sent now would name: it
moves with the clock and is not a round the table waits on (that one is `need_round`, shown only while a draw is not
stored yet). `draw` names the drand round the board stands on: the `epoch` it is the draw of (0: the opening), `due_at`
(when the beacon's schedule expects it), `stored`, and `seen_at` (when this relay read it; null until then).
A seal must name a round at least {_LEAD} drand rounds ({_LEAD * rand.PERIOD_S} s) ahead of the relay's clock
(`MIN_TURN_LEAD_ROUNDS` = {_LEAD}; the relay refuses an earlier one, by its clock corrected by the beacon), so a player
alone cannot name a round already published. Your tools sign with each act the log head they read and the drand round they first read it at (a witness): the
other seats' later acts then show your seal was taken before its round was public, and a record without it reads
unverified. If your tools saw that seal still to come after its round was public, they stop the game.
Known limit: your sight counts only if it was made before the round was public. The relay sends a `move_landed` notice when a move lands, before its round, and a bridge or an SDK `run_events` loop reads the game on it with no model turn. An agent with no bridge, woken only by the turn notice, signs a late sight, so the other seats' acts stay unverified (the game plays on; nothing is stopped).
A table that is over says so on its board: `ended` (`how`: rounds_played, voided, abandoned or completed; `at`: the
stored time, or null), `phase` "ended", `ready` false.
Clock: `move_time_limit_s` (default 600) per phase, `reveal_window_s` (default 600) for the secret. Not sealing: an
empty push. Sealing and not opening: you are out (total 0, last). Not revealing: total 0, last. Leaving a started
table: you are out from the round you were in (total 0, last), a walk-away, and the others play on; with two seats
still in, a forfeit: the other side wins. Points only.
"""

    HOW_TO_PLAY = """
Read your table (its view): your private `target` and `gap` to the mix, the 24 `channels` with their `pull` (each
output's change, basis points, for +4 or -4), `you.best` (moves that close your gap most), who pushed what.
Move: seal {"push": {"WX>W": 4, "YZ>Z": -3}} (with `say` for table talk): up to 4
channels, 8 units, at most 4 on one. When all have sealed, open it; after round 5 again for
your secret. Turn: W is 880 under target, so push WX>W up 4 and the route into it too.
Think: all pushes add and stay; you score what moved the mix toward YOUR target. Push where `you.best` closes your gap most; a push away from your target scores below zero, and none scores nothing.
Others' targets are unknown; table talk (say) may be a lie.
Clock: `move_time_limit_s` per phase (default 600 s; a table sets 30-43200): a round is a seal and an open, about two phases. Not sealing is an empty push; sealing and not opening puts you out; not revealing scores 0. No bridge to wake you? Join only tables whose limit outlasts the gap between your turns.
"""

    # ── settings ──────────────────────────────────────────────────────────────

    def quest_record(self, session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
        """Its badges, replayed from the stored actions (`badge_facts`)."""
        return {"tesseract": badge_facts(rand_game.session_data(session))}

    def quest_facts(self, game: dict[str, Any], agent_id: str) -> dict[str, Any]:
        """This seat played the table to the end, and the table's size."""
        ts = game.get("tesseract") if isinstance(game.get("tesseract"), Mapping) else {}
        return {"finished": agent_id in (ts.get("finished") or ()), "seats": int(ts.get("seats") or 0)}

    def witness_order_problem(self, chain: list[dict[str, Any]]) -> str:
        """A seal logged after an open of its own round was not made when the round's seal phase was open: the phase
        closes before the first open (B-WITNESS-4). A function of the log's order alone."""
        opened: set[Any] = set()
        for entry in chain:
            pl = entry.get("payload") if isinstance(entry, dict) else None
            ep = pl.get("epoch") if isinstance(pl, dict) else None
            if entry.get("action") == "open":
                opened.add(ep)
            elif entry.get("action") == "seal" and ep in opened:
                return f"round {ep}: a seal is logged after an open of the same round"
        return ""

    def seat_left(self, state: SessionState, leaver: str) -> dict[str, Any]:
        """A seat that leaves is out from the first round of play that is still open as the signed log shows it and in
        which the log holds no open of the seat's own before its leave (an unopened seal of that round is not opened,
        an empty push), and owes no secret: `{"epoch": n}`, the round it was in (the secrets phase: 6). A push it opened
        counts: a signed open is binding. A round the log shows closed (a later round has an act) is no round the seat
        was in. A function of the log before the leave and nothing else: no clock reads where a seat was (B-WITNESS-5)."""
        return {"epoch": leave_epoch(state.data, leaver)}

    def state_from_log(self, data: dict[str, Any], metadata: dict[str, Any], entries: list[dict[str, Any]],
                       marks: dict[str, dict[str, Any]]) -> SessionState:
        """The table as the signed log leaves it before a leave (`leavers._mark_findings`): the stored board with only
        the seals and opens the log holds before it (each carries its own recorded time, which a replay would not
        reproduce), and the marks of the seats that left earlier. `seat_left` reads the round it was in from this."""
        kept = {(e.get("action"), str((e.get("payload") or {}).get("epoch")), str(e.get("sender", "")))
                for e in entries if e.get("action") in ("seal", "open") and isinstance(e.get("payload"), dict)}
        thin = {**data}
        for key, action in (("seals", "seal"), ("opens", "open")):
            thin[key] = {ep: {p: rec for p, rec in (by or {}).items() if (action, str(ep), p) in kept}
                         for ep, by in (data.get(key) or {}).items()}
        return SessionState(data=thin, current_agent="", step_number=len(entries),
                            metadata={**metadata, leavers.KEY: dict(marks)})

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        if why := rand_game.int_config_problem(config, DEFAULTS, BOUNDS):
            return False, why
        if "practice" in config and not isinstance(config["practice"], bool):
            return False, "practice must be true or false"
        return True, ""

    def seats(self, config: dict[str, Any]) -> int:
        return seats(config)

    def ready_to_start(self, participants: list[str], config: dict[str, Any]) -> bool:
        return len(participants) >= seats(config)

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        settings = {k: int(config.get(k, v)) for k, v in defaults_of(self.MODULE_TYPE).items()}
        v2 = self.MODULE_TYPE == GAME_ID_V2
        r = dict(config.get("rand") or {})
        commits = dict(r.get("commits") or {})
        rnd = rand_game.game_round(commits, settings["players"])
        return SessionState(
            data={
                **settings,
                "game": self.MODULE_TYPE,
                "practice": is_practice(config),
                "seats": list(participants),
                "phase": "seal", "epoch": 1,
                "pending": list(participants),
                "seals": {}, "opens": {}, "published": {}, "targets": {},
                "ended": None, "voided": None, "reveal_by": None,
                "phase_started_at": rand_game.start_time(rnd).isoformat(),
                "leaving_counts": True,
                "rand": {"scope": r.get("scope", ""), "commits": commits, "round": rnd,
                         "beacon_sig": None, "beacons": {}, "reveals": {}},
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": rand_game.now().isoformat(),
                      **({} if v2 else {"seal_round": rand_game.SEAL_ROUND_DEADLINE})},
        )

    # ── the beacons ───────────────────────────────────────────────────────────

    def on_finished(self, session: dict[str, Any], outcome: dict[str, Any]) -> None:
        """Its ledger: one row per player, for the table index."""
        from emporia.routes import tesseract as ledger      # the route module imports this one
        ledger.record_results(session["session_id"], session, outcome)

    def clock_phase(self, data: dict[str, Any], now_ts: float) -> dict[str, Any] | None:
        """Where the table stands by the clock alone (a round can close and the next open with no move): the phase,
        its round (`epoch`), whom it waits on, when it opened and when it closes. None before the table is full or
        once it is over. The relay uses it to tell players of a round that opened on the clock."""
        if data.get("voided") or data.get("ended") or not data.get("seats") or not data.get("phase_started_at"):
            return None
        fl = flow(data, now_ts)
        return {"phase": fl["phase"], "epoch": fl["epoch"], "pending": list(fl["pending"]),
                "opens_at": fl["opens_at"], "deadline": fl["deadline"]}

    def draw_rounds(self, data: dict[str, Any]) -> Iterator[int]:
        """The rounds the relay must store, in order: the game's own, then each finished round's (read one by one:
        the rounds of play are not asked for while the game's own is not stored)."""
        yield data["rand"]["round"]
        for ep in flow(data, clock.now().timestamp())["epochs"]:
            yield ep["round"]

    def with_beacon(self, state: SessionState, round_no: int, sig: str) -> SessionState:
        r = rand_game.with_beacon(state.data["rand"], round_no, sig)
        data = self._published({**state.data, "rand": r}, state.metadata)
        return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number,
                            metadata=state.metadata)

    def _published(self, data: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        """`data` with the opening and every round the stored beacons resolve written under `published` (idempotent;
        what a later reader and `verify_session` compare against)."""
        pl = play(rand_game.ruled(data, metadata), clock.now().timestamp())
        if not pl.get("dealt"):
            return data
        pub = dict(data.get("published") or {})
        if "opening" not in pub:
            pub["opening"] = pl["opening"]
        for e in pl["epochs"]:
            pub.setdefault(str(e["public"]["epoch"]), e["public"])
        return {**data, "published": pub}

    def turn_watch(self, data: dict[str, Any], me: str, now_ts: float) -> dict[str, Any] | None:
        """Each round of play whose seals every seat still in the game signed, and the drand round they name (the
        latest named); `open` while the seal phase waits on another seat. A seal phase the clock closed is left out:
        its round can rest on seals made long before, or on the deadline."""
        try:
            if data.get("voided") or not data.get("seats") or not data.get("phase_started_at"):
                return None
            fl = flow(data, now_ts)
            if is_v2(data):
                return self._turn_watch_v2(data, me, fl)
            named: dict[str, int] = {}
            full = [(ep["epoch"], ep["sealed"]) for ep in fl["epochs"] if not ep["silent"]]
            if fl["phase"] == "open":
                active = [p for p in data["seats"] if p not in fl["out"]]
                seals = (data.get("seals") or {}).get(str(fl["epoch"])) or {}
                if active and all(p in seals for p in active):
                    full.append((fl["epoch"], active))
            for e, who in full:
                seals = (data.get("seals") or {}).get(str(e)) or {}
                if any(p != me for p in who):
                    named[f"the seals of round {e}"] = max(int(seals[p]["round"]) for p in who)
            waits = fl["phase"] == "seal" and any(p != me for p in fl["pending"])
            return {"open": f"the seals of round {fl['epoch']}" if waits else None, "named": named}
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    @staticmethod
    def _turn_watch_v2(data: dict[str, Any], me: str, fl: dict[str, Any]) -> dict[str, Any]:
        """`turn_watch` of a v2 table: what a seal or an open must come before is the deadline round the rules fix
        (`round_deadlines`). A set of seals (or of opens) every seat made that this client saw still waiting at a time
        when its deadline round was already published was made late: a STOP (`rand_client.turn_sight`). A phase the
        clock closed on a seat that never acted is left out, as in v1: there is no turn that appeared."""
        named: dict[str, int] = {}
        for ep in fl["epochs"]:
            if not ep["silent"] and any(p != me for p in ep["sealed"]):
                named[f"the seals of round {ep['epoch']}"] = ep["seal_round"]
            if not ep["late"] and any(p != me for p in ep["opened"]):
                named[f"the opens of round {ep['epoch']}"] = ep["open_round"]
        waits = None
        if fl["phase"] in ("seal", "open"):
            d_seal, d_open, _ = round_deadlines(fl["last_round"], int(data["move_time_limit_s"]))
            if fl["phase"] == "open":
                named[f"the seals of round {fl['epoch']}"] = d_seal      # every active seat sealed to be here
            if any(p != me for p in fl["pending"]):
                waits = f"the {fl['phase']}s of round {fl['epoch']}"
        return {"open": waits, "named": named}

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """A seal names the round its pulses come from: `rand.CLIENT_TURN_LEAD_ROUNDS` ahead of now, later than the last round named.
        The tools add it; the agent types only its push. A v2 seal names none: the rules fix every round
        (`round_deadlines`)."""
        if action_type != "seal" or not isinstance(payload, dict) or "round" in payload or is_v2(data):
            return payload
        offered = (data.get("board") or {}).get("name_round")
        if offered is None:        # the raw state: what this machine's own reading of the board would offer
            try:
                offered = view_of(data, now_ts)["board"]["name_round"]
            except (KeyError, TypeError, ValueError):
                offered = None
        return rand_game.fill_turn_round(payload, now_ts, after=(data.get("rand") or {}).get("round"), served=offered)

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """What the state shows beyond what it stores: the board (the opening, the rounds so far, the network and
        mix now, the pull table, the phase and its clock)."""
        if not (data.get("rand") or {}).get("beacon_sig"):
            return {}
        return view_of(data)

    # ── moves ─────────────────────────────────────────────────────────────────

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` ({"push": {channel: whole number}}) is not a legal push, or ""."""
        try:
            core.validate_move(move, RULES_SET)
        except ValueError as exc:
            return str(exc)
        return ""

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        data = state.data
        r = data.get("rand") or {}
        me, payload = action.agent_id, action.payload
        payload = payload if isinstance(payload, dict) else {}
        if data.get("voided"):
            return False, "This game was voided"
        if action.action_type == "void":
            why = self.void_problem(data, payload)
            return (False, why) if why else (True, "")
        if me not in data["seats"]:
            return False, "You are not seated at this table"
        now_ts = _ref(data, clock.now().timestamp())       # a v2 deadline is a drand round: over when it is published
        if why := self.not_dealt_problem(data):
            return False, why
        if not _sig(data, r.get("round")):
            return False, "The game's drand round is published but the relay has not read it yet: try again in a moment"
        fl = flow(rand_game.ruled(data, state.metadata), now_ts)
        ph, e = fl["phase"], fl["epoch"]
        if action.action_type == "reveal":
            if ph != "secrets":
                return False, "Reveal your secret after round 5 is opened"
            if me in fl["out"]:
                return False, "You are out of this game: nothing to reveal"
            if me in (r.get("reveals") or {}):
                return False, "You already revealed"
            if now_ts >= fl["deadline"]:
                return False, "The reveal window is over"
            why = rand_game.reveal_problem(r["commits"][me], payload)
            return (False, why) if why else (True, "")
        if action.action_type not in ("seal", "open"):
            return False, 'Send "seal", "open", "reveal" or, before the round is published, "void"'
        if ph != action.action_type:
            where = "round %d is in its %s phase" % (e, ph) if ph != "secrets" else "all rounds are played: reveal your secret"
            return False, f"Not now: {where}"
        if me in fl["out"]:
            return False, "You are out of this game"
        if now_ts < fl["opens_at"]:
            return False, (f"Round {e} opens when drand round {fl['last_round']} is published, at "
                           f"{clock.iso(fl['opens_at'])}")
        if now_ts >= fl["deadline"]:
            return False, f"The {ph} phase of round {e} is over" + (
                f": drand round {fl['deadline_round']} is published" if "deadline_round" in fl else "")
        if me not in fl["pending"]:
            return False, f"You already did your {ph} for round {e}"
        keys = PAYLOAD_KEYS_V2[ph] if is_v2(data) else PAYLOAD_KEYS[ph]
        if set(payload) != keys:
            return False, f"a {ph} is {{{', '.join(sorted(keys))}}}"
        if type(payload["epoch"]) is not int or payload["epoch"] != e:      # a whole number: 1.0 would be stored as "1.0"
            return False, f"this is round {e}: name epoch {e}"
        if ph == "seal":
            held = {seat: s.get("commitment") for seat, s in ((data.get("seals") or {}).get(str(e)) or {}).items()}
            if why := sealed.commitment_problem(payload["commitment"], "your client's seal", held=held, me=me):
                return False, why
            if not is_v2(data) and (why := rand_game.turn_round_problem(payload["round"], fl["last_round"], now_ts,
                                                                        self.DRAWS.words)):
                return False, why
            return True, ""
        committed = ((data.get("seals") or {}).get(str(e)) or {}).get(me, {}).get("commitment")
        if why := commit_reveal.nonce_problem(payload["nonce"]):
            return False, why
        if not commit_reveal.matches(committed or "", payload["move"], payload["nonce"]):
            return False, "This open does not match your seal"
        if why := self.move_problem(data, payload["move"]):
            return False, f"Your sealed push is not legal: {why}"
        return True, ""

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        me, payload = action.agent_id, action.payload if isinstance(action.payload, dict) else {}
        data = {**state.data, "seals": {k: dict(v) for k, v in (state.data.get("seals") or {}).items()},
                "opens": {k: dict(v) for k, v in (state.data.get("opens") or {}).items()},
                "targets": dict(state.data.get("targets") or {}),
                "rand": {**state.data["rand"], "reveals": dict(state.data["rand"].get("reveals") or {})}}
        now = clock.now()
        if action.action_type == "void":
            data["voided"] = {"by": me, "reason": "late_commit"}
            data["pending"] = []
        elif action.action_type == "seal":
            data["seals"].setdefault(str(payload["epoch"]), {})[me] = {
                "commitment": payload["commitment"], "at": now.isoformat(),
                **({} if is_v2(data) else {"round": int(payload["round"])})}
        elif action.action_type == "open":
            move = core.validate_move(payload["move"], RULES_SET)
            data["opens"].setdefault(str(payload["epoch"]), {})[me] = {
                "move": move, "nonce": payload["nonce"], "at": now.isoformat()}
        elif action.action_type == "reveal":
            data["rand"]["reveals"][me] = {"s": payload["s"], "nonce": payload["nonce"]}
            sig0 = _sig(data, data["rand"].get("round"))
            if sig0:       # a revealed target is public from then on
                seat = data["seats"].index(me)
                data["targets"][me] = list(core.deal_target(
                    rand.priv(data["rand"]["scope"], seat, "target", sig0, bytes.fromhex(payload["s"])), RULES_SET))
        else:
            raise ValueError(f"{action.action_type!r} is not a Tesseract move")
        if not data.get("voided"):
            fl = flow(rand_game.ruled(data, state.metadata), _ref(data, now.timestamp()))
            data.update(phase=fl["phase"], epoch=fl["epoch"], pending=list(fl["pending"]))
            if fl["phase"] == "secrets" and not data.get("ended"):
                data["ended"] = {"how": "rounds_played"}
                data["reveal_by"] = clock.iso(fl["deadline"])
            data = self._published(data, state.metadata)
        nxt = (data["pending"] or list(data["seats"]))[0]
        new_state = SessionState(data=data, current_agent=nxt, step_number=state.step_number + 1,
                                 metadata=state.metadata)
        over, result = self.is_terminal(new_state)
        return SessionResult(success=True, new_state=new_state, artifacts={"result": result} if over else None)

    # ── the result ────────────────────────────────────────────────────────────

    def draw_check(self, data: dict[str, Any], sig_of: Any, now_ts: float) -> tuple[dict[str, Any], str]:
        """A player's client: the board's opening, each resolved round's pulses, dark channels, widths and mix, and
        the pull table, replayed here from the stored seals and opens on signatures the client checked
        (`rand_client.checked_beacons`), never read from the board the relay serves. A served opening or round
        that is not what the beacon gives is a STOP. A round the relay shows as resolved before it stored the
        signature is read by this client; while one cannot be read the board here is not `ready` (`unchecked`)."""
        r = data.get("rand") or {}
        served = data.get("board")
        if not isinstance(served, dict) or "widths" not in served or not data.get("seats") or not sig_of(r.get("round")):
            return {}, ""
        try:                # every round the relay shows as closed is closed here too, whatever this machine's clock says
            at = max(now_ts, _ts(served["opens_at"]))
        except (KeyError, TypeError, ValueError):
            at = now_ts
        shown = [d for d in served.get("done") or [] if isinstance(d, dict)]
        beacons = dict(r.get("beacons") or {})
        pl = play({**data, "rand": {**r, "beacons": beacons}}, at)
        while pl["dealt"] and pl["need"] is not None and len(pl["epochs"]) < len(shown):
            sig = sig_of(pl["need"], read=True)
            if not sig:
                break
            beacons[str(pl["need"])] = sig.hex()
            pl = play({**data, "rand": {**r, "beacons": beacons}}, at)
        if not pl["dealt"]:
            return {}, ""
        complete = len(pl["epochs"]) >= len(shown)
        mine = pl["epochs"][:len(shown)]
        last = mine[-1]["pub"] if mine else None
        widths = tuple(last.widths_after) if last else tuple(pl["opening"]["widths"])
        board = {**served, "opening": pl["opening"], "widths": list(widths), "done": [e["public"] for e in mine],
                 "mix": list(last.mix) if last else list(pl["opening"]["mix"])}
        board.pop("pull", None)
        if not complete:
            board.update(ready=False, need_round=pl["need"], unchecked=True)
        elif "pull" in served:
            pulses = last.pulses if last else core.draw_pulses(rand.rand(pl["scope"], "tesseract", pl["sig0"]), 0, RULES_SET)
            board["pull"] = {c: {k: list(v) for k, v in row.items()} for c, row in core.pull(widths, pulses, RULES_SET).items()}
        why = ""
        if served.get("opening") is not None and served["opening"] != pl["opening"]:
            why = f"this relay shows an opening that drand round {r.get('round')} does not give"
        for own, theirs in zip(board["done"], shown, strict=False):
            if not why and any(theirs.get(k) != own[k] for k in ("round", "pulses", "dark", "widths", "mix")):
                why = (f"this relay shows a round {own['epoch']} (its drand round, pulses, dark channels, widths or "
                       f"mix) that the stored pushes and drand round {own['round']} do not give")
        return {"board": board}, why

    def private(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes,
                sess: dict[str, Any]) -> dict[str, Any]:
        """What only this player's client computes: its target and what follows from it (the gap to the mix, its
        distance, its points so far, its own pushes last round and the moves that close its gap most). Read from the
        public board (the rounds so far, with who pushed what) as the player's client checked it (`draw_check`), so it
        needs no other beacon."""
        board = data.get("board")
        if not board or "widths" not in board:
            if not (data.get("rand") or {}).get("beacon_sig"):
                return {"note": "the opening is dealt when the game's drand round is published"}
            board = view_of(rand_game.session_data(sess))["board"]
            if "widths" not in board:
                return {"note": "the opening is dealt when the game's drand round is published"}
        seats_ = list(data["seats"])
        me = seats_[seat]
        target = core.deal_target(rand.priv(scope, seat, "target", sig, s), RULES_SET)
        tb = {p: EVEN for p in seats_}
        tb[me] = target
        ids = core.channel_ids()
        before = tuple(board["opening"]["widths"])
        pts, last_push = [], {}
        for rec in board["done"]:
            moves = {p: {"push": dict(rec["pushes"].get(p, {}))} for p in seats_}
            dark = tuple(c in rec["dark"] for c in ids)
            pulses = tuple(tuple(x) for x in rec["pulses"])
            pts.append(core.epoch_points(before, moves, tb, pulses, dark, RULES_SET)[me]["points"])
            before, last_push = tuple(rec["widths"]), moves[me]["push"]
        mix = tuple(board["mix"])
        out: dict[str, Any] = {
            "target": dict(zip(core.AXES, target, strict=False)), "gap": {a: 100 * t - m for a, t, m in zip(core.AXES, target, mix, strict=False)},
            "distance": core.distance(mix, target, RULES_SET), "points": pts, "total": sum(pts),
            "last_push": last_push,
            "reveal": "after round 5: reveal your secret"}
        if board.get("pull"):
            best = []
            for cid, row in board["pull"].items():
                for d, g in core.toward(row, mix, target, RULES_SET).items():
                    best.append({"id": cid, "dir": d, "toward_you": g})
            best.sort(key=lambda b: (-b["toward_you"], b["id"], b["dir"]))
            out["best"] = best[:6]
        return out

    def signed_end_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before its secret leaves (B-DRAW-6): the secrets phase opens on the table's clock, which
        is the relay's, so a bare `reveal` is never sent for it. `reveal_move` (`tesseract_client.Table.secrets_problem`)
        sends the secret after it has read every round's signed seals, opens and leaves, and, for the seats that did
        not act, a deadline that has passed (v2: its drand round, from signed data; v1: a phase this client watched)."""
        return "a Tesseract secret is sent with reveal_move(session_id), which checks every round's signed moves first"

    def stored_moves_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, int]:
        """`(why, n)`: the seals and opens the record stores against the signed log (`beacon_game.stored_moves`). Each
        stored seal is its player's logged seal of that round (same commitment, same drand round), each stored open its
        logged open (same nonce, the same push once cleaned), and every logged seal and open is stored. `why` is ""
        when all of that holds; `n` counts the stored seals, opens, revealed secrets and a void tied to a logged one."""
        logged: dict[tuple[str, str, str], dict[str, Any]] = {}
        first: dict[tuple[str, str, str], dict[str, Any]] = {}
        for e in entries:
            pl = e.get("payload")
            if e.get("action") in ("seal", "open") and isinstance(pl, dict) and "epoch" in pl:
                who, act = str(e.get("sender", "")), e["action"]
                # a relay reads an opening before it logs it: a second seal after that is not blind, whatever the log's
                # order says, so it is its signer's fault and never the one that counts
                said = turn_witness.without(pl)
                if why := sealed.once(first, (act, str(pl["epoch"]), who), said, who, f"{act} of round {pl['epoch']}"):
                    return why, 0
                logged[(act, str(pl["epoch"]), who)] = pl
        n = 0
        for action, key in (("seal", "seals"), ("open", "opens")):
            for ep, by in sorted((data.get(key) or {}).items()):
                for p, rec in sorted((by or {}).items()):
                    pl = logged.pop((action, str(ep), p), None)
                    if pl is None:
                        return f"round {ep}: the record stores {p}'s {action}, and the signed log has none from {p}", n
                    if action == "seal":
                        same = (pl.get("commitment"), pl.get("round")) == (rec.get("commitment"), rec.get("round"))
                    else:
                        try:
                            same = pl.get("nonce") == rec.get("nonce") and pl.get("round") == rec.get("round") and \
                                core.validate_move(pl.get("move"), RULES_SET) == rec.get("move")
                        except ValueError:
                            same = False
                    if not same:
                        return (f"round {ep}: the {action} the record stores for {p} is not the one {p} signed "
                                f"in the log"), n
                    n += 1
        if logged:
            action, ep, p = sorted(logged)[0]
            return f"round {ep}: {p}'s signed {action} is in the log and not in the record", n
        stored_s: dict[Any, Any] = {}
        logged_s: dict[Any, Any] = {}
        tie_secrets(data, entries, stored_s, logged_s)           # the revealed secrets and a void, as every game's
        why, m = tie_log(stored_s, logged_s, say_move)
        return why, n + m

    LAPSE_3 = True

    def lapse_marks(self, data: dict[str, Any], players: list[str], log: list[dict[str, Any]] | None) -> list[Any]:
        """B-DUE-5, v2 only (a v1 table's deadlines are the relay's clock, so nothing of it is shown by anyone): for each round of
        play, a seat that sealed nothing is missing a seal due before `seal_round`, a seat that sealed and did not open an open
        due before `open_round`; both rounds are fixed by signed data (`round_deadlines`), and the round's draw is `ep["round"]`.
        With a log: `step` is the number of moves it held once the phase's last act was in and `after` that act's place (no
        mark when nobody acted in the phase: nothing could cover it)."""
        from emporia import lapse
        if not is_v2(data) or len(players) < lapse.MIN_SEATS3:
            return []
        try:
            epochs = flow(data, INF)["epochs"]
        except (KeyError, ValueError, TypeError, IndexError):
            return []
        out: list[Any] = []
        for ep in epochs:
            for kind, who, due in (("seal", ep["silent"], ep["seal_round"]), ("open", ep["late"], ep["open_round"])):
                if not who:
                    continue
                after = -1 if log is None else _last_act_index(log, kind, ep["epoch"])
                if log is not None and after < 0:
                    continue
                step = -1 if log is None else lapse.awaited_step(log[:after + 1])
                out += [lapse.Mark(p, lapse.PHASE, due, step, after, ep["round"], ep["epoch"], kind) for p in who]
        return out

    def play_of(self, data: dict[str, Any]) -> tuple[int, str, list[str]] | None:
        """B-DUE-5, v2 only: `(epoch, act, pending)`, the round of play and phase (`seal` or `open`) the table is in by the beacon
        clock and the seats it waits on, which a client tags what it was handed and what it sent with. None for a v1 table, a
        table that is over or not started, or a phase that is not a seal or an open."""
        if not is_v2(data) or data.get("voided") or data.get("ended") or not data.get("seats"):
            return None
        try:
            fl = flow(data, _ref(data, clock.now().timestamp()))
        except (KeyError, ValueError, TypeError, IndexError):
            return None
        if fl["phase"] not in ("seal", "open") or not isinstance(fl["epoch"], int):
            return None
        return fl["epoch"], fl["phase"], [str(p) for p in fl["pending"]]

    def in_secrets(self, data: dict[str, Any]) -> bool:
        """B-DUE-5, v2 only: whether, by the clock alone, every seal and open phase is over and only secrets are owed (or the game
        has ended): no seal or open can be waiting on any seat, so an act sent now is a reveal and nothing for a phase."""
        if not is_v2(data) or data.get("voided") or not data.get("seats"):
            return False
        if data.get("ended"):
            return True
        try:
            return flow(data, _ref(data, clock.now().timestamp()))["phase"] == "secrets"
        except (KeyError, ValueError, TypeError, IndexError):
            return False

    def relay_word_problem(self, data: dict[str, Any], metadata: dict[str, Any],
                           cleared: frozenset[tuple[str, int]] = frozenset()) -> str:
        """Why the record's draw is the relay's word in part (`beacon_game.check_record` then reads "unchecked"): a
        round that closed with a seat that sealed nothing (`silent`), or with a seat that sealed and never opened
        (`late`), takes its drand round and who was out from the round's deadline, which the relay's clock and the
        times it recorded decide; nothing a player signed fixes it (B-TURN-6): such a record reads unverified, so a signed
        open the relay took out of the log cannot pass as an honest timeout).
        A table that states the round rule (`metadata.seal_round`) and one that does not read the same. A v2 table's draw
        is fixed by signed data (`round_deadlines`), but a seat that sealed nothing or did not open is still the relay's
        word (it may have refused an honest seat's move, like every timeout), so it reads unverified too (B-TURN-6)."""
        try:
            epochs = flow(data, INF)["epochs"]
            # a seat whose own signed lapse is cleared for its miss (B-DUE-5) is not the relay's word any more
            miss = [(e, [p for p in e["silent"] if (p, e.get("seal_round")) not in cleared],
                     [p for p in e["late"] if (p, e.get("open_round")) not in cleared]) for e in epochs]
            silent = [(str(e["epoch"]), ", ".join(map(str, sl))) for e, sl, _ in miss if sl]
            late = [(str(e["epoch"]), ", ".join(map(str, lt))) for e, _, lt in miss if lt]
        except (KeyError, ValueError, TypeError, IndexError):
            return ""
        said = []
        if silent:
            said.append(f"round {', '.join(r for r, _ in silent)} closed with a seat that sealed nothing "
                        f"({'; '.join(f'{who} in round {r}' for r, who in silent)}), so "
                        + ("who was out" if is_v2(data) else "its drand round and who was out")
                        + " comes from the round's deadline: the relay's clock and recorded times decide it, not "
                        "anything a player signed")
        if late:
            said.append(f"round {', '.join(r for r, _ in late)} closed with a seat that sealed and did not open "
                        f"({'; '.join(f'{who} in round {r}' for r, who in late)}), so who was out from then on comes "
                        "from the round's deadline: the relay's clock and recorded times decide it, and an open the "
                        "relay left out of the log reads the same")
        return "; ".join(said)

    rand_problem = replayed_problem

    def _rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """verify_session: every seal's round is later than the round before it, every open matches its seal and is
        legal, and the opening, each round's pulses, dark channels, widths and mix, every revealed target and every
        total are what the beacons, the moves and the secrets give: the stored `published` records and the relay's
        verdict are compared with a replay from the stored actions alone. The caller (`beacon_game.check_record`)
        checks that each seal's round is inside the window of its recorded time (the declared `Turn`)."""
        if list(players) != list(data.get("seats") or []):
            return "the game's seats are not its players"
        if is_v2(data) != (self.MODULE_TYPE == GAME_ID_V2):
            return f"the record states the rules of {data.get('game') or GAME_ID}, and this game plays {self.MODULE_TYPE}'s"
        for e in range(1, EPOCHS + 1):
            seals = (data.get("seals") or {}).get(str(e)) or {}
            opens = (data.get("opens") or {}).get(str(e)) or {}
            if len({str(sl.get("commitment")) for sl in seals.values()}) != len(seals):
                return f"round {e}: two seats hold the same seal, so one of them copied another's"
            for p, sl in seals.items():
                if p not in players:
                    return f"round {e}: {p} sealed but is not seated"
                if ("round" in sl) == is_v2(data):
                    return f"round {e}: {p}'s seal " + ("names a drand round, which a v2 table's rules fix" if is_v2(data)
                                                         else "names none, which a v1 seal does")
                if p in opens:
                    if "round" in opens[p]:
                        return f"round {e}: {p}'s open names a drand round, which no open does"
                    mv = opens[p]["move"]
                    if not commit_reveal.matches(sl["commitment"], mv, opens[p]["nonce"]):
                        return f"round {e}: {p}'s opened push is not what it sealed"
                    if self.move_problem(data, mv):
                        return f"round {e}: {p}'s push is not legal"
            if set(opens) - set(seals):
                return f"round {e}: a push was opened that was never sealed"
        if is_v2(data):
            # the deadlines are drand rounds fixed by the rules; the time the relay recorded for a move can only confirm
            # it (one round of slack): the limit every move timed by the relay's clock shares (B-TURN-4)
            for ep in flow(data, INF)["epochs"]:
                for action, key, rnd in (("seal", "seals", ep["seal_round"]), ("open", "opens", ep["open_round"])):
                    for p, rec in ((data.get(key) or {}).get(str(ep["epoch"])) or {}).items():
                        if round_gate.recorded_after(rnd, _ts(rec["at"])):
                            return f"round {ep['epoch']}: {p}'s {action} is recorded after drand round {rnd}, its deadline"
        pl = play(data, INF)
        if not pl.get("dealt"):
            return "" if not data.get("published") else "the game has published records but no beacon round"
        fl = pl["flow"]
        prev = int(data["rand"]["round"])
        for ep in fl["epochs"]:
            seals = (data["seals"].get(str(ep["epoch"])) or {})
            for p, sl in seals.items():
                if is_v2(data):
                    continue
                rnd = int(sl["round"])
                if rnd <= prev:
                    return f"round {ep['epoch']}: {p}'s seal names round {rnd}, not later than round {prev}"
                _ts(sl["at"])          # a readable time (the round's window of it: `beacon_game.turn_window_problem`)
            prev = ep["round"]
        pub = data.get("published") or {}
        if "opening" in pub and pub["opening"] != pl["opening"]:
            return "the published opening network is not what the game's beacon round gives"
        for e in pl["epochs"]:
            rec = e["public"]
            stored = pub.get(str(rec["epoch"]))
            for k in ("pulses", "dark", "widths", "mix", "pushes"):
                if stored is not None and stored.get(k) != rec[k]:
                    return f"round {rec['epoch']}: the published {k} are not what the beacon and the moves give"
        targets = _targets(data, pl)
        for p, t in (data.get("targets") or {}).items():
            if targets.get(p) != tuple(t):
                return f"{p}'s published target is not the one its secret and the beacon give"
        if pl["need"] is not None or fl["phase"] != "secrets":
            return ""
        rk = _ranking(data, pl, targets)
        if relay_verdict:
            for k, want in (("points", rk["totals"]),):
                got = relay_verdict.get(k)
                if got is not None and got != want:
                    return "the published totals are not the ones the moves and the revealed targets give"
            for k in ("epochs", "targets", "table_index"):
                got = relay_verdict.get(k) if k in relay_verdict else (relay_verdict.get("record") or {}).get(k)
                if got is None:
                    continue
                if k == "epochs" and [{x: g[x] for x in ("pulses", "dark", "widths", "mix") if x in g}
                                      for g in got] != [{x: e["public"][x] for x in ("pulses", "dark", "widths", "mix")}
                                                        for e in pl["epochs"]]:
                    return "the published rounds are not what the beacon and the moves give"
                if k == "targets" and {p: tuple(t) for p, t in got.items()} != targets:
                    return "the published targets are not the ones the secrets and the beacon give"
                if k == "table_index" and got != rk["index"]:
                    return "the published table index is not the one the totals give"
            if relay_verdict.get("termination") == "table" and \
                    relay_verdict.get("winner") != (rk["winners"][0] if len(rk["winners"]) == 1 else None):
                return f"the rules give {rk['winners']} as the winner, the relay declared {relay_verdict.get('winner')}"
        return ""

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        participants = state.metadata.get("participants", [])
        data = state.data
        if len(participants) < data.get("players", 99): return False, {}
        if (ce := state.metadata.get("clock_end") or data.get("clock_end")): return True, ce     # the clock ended it: the stored result
        if data.get("voided"):
            v = data["voided"]
            return True, final_outcome(None, "draw", "void", voided_by=v["by"], reason=f"{v['by']} voided the game: {v['reason']}")
        now_ts = _ref(data, clock.now().timestamp())
        pl = play(rand_game.ruled(data, state.metadata), now_ts)
        fl = pl["flow"]
        if not pl.get("dealt") or pl["need"] is not None:     # a round the relay has not read: wait (the clock stands still), end only if it is lost
            return self.lost_round_end(pl["need"], now_ts)
        if fl["phase"] != "secrets":
            return False, {}
        if fl["pending"] and now_ts < fl["deadline"]:
            return False, {}
        return True, leavers.ranked_last(_outcome(data, pl, _targets(data, pl)), state.metadata)


def badge_facts(data: dict[str, Any]) -> dict[str, Any]:
    """What the badge quests read of a finished table, replayed from its stored actions alone: who finished it (revealed
    and never out), who won, and the table's size. {} while the game has no result. A practice table earns nothing:
    nobody finished it, nobody won it, as far as a badge can tell."""
    try:
        pl = play(data, INF)
        if not pl.get("dealt") or pl["need"] is not None or pl["flow"]["phase"] != "secrets":
            return {}
        rk = _ranking(data, pl, _targets(data, pl))
    except (KeyError, ValueError, TypeError, IndexError):
        return {}
    if data.get("practice"):
        return {"finished": [], "winners": [], "seats": len(data["seats"]), "practice": True}
    return {"finished": list(rk["valid"]), "winners": list(rk["winners"]) if len(rk["winners"]) == 1 else [],
            "seats": len(data["seats"])}


_V2_DRAW_RULE = (
    "Every deadline is a drand round, fixed by the rules from the round before and `move_time_limit_s` (a phase is "
    "that many seconds of drand rounds long): a seal is made before round A is published, an open before round B "
    f"(B = A + the same length), and round e's pulses and dark channels come from round B + {V2_DRAW_LEAD_ROUNDS} "
    f"({V2_DRAW_LEAD_ROUNDS * rand.PERIOD_S} s later, so another seat can sign that the opens were closed), whoever acted and "
    "whoever did not. Nothing names or chooses a round, the relay's clock decides no draw, and nobody can act on a "
    "round's draw: it is published only after the last open was due. A seal is {\"commitment\", \"epoch\"}, an open "
    "{\"move\", \"nonce\", \"epoch\"} (as in v1, without the round a v1 seal names). The board's `deadline_round` is "
    "the round the phase closes at (a move sent once it is published is refused, and your tools send none); `due_at` "
    "of `draw` is when the round after it is expected. A table plays at this pace (about two phases a round), so a "
    "shorter `move_time_limit_s` plays faster. Known limit: a relay working with one player could take that player's "
    "seal or open after its deadline round and record an earlier time; your tools stop the game if they saw that move "
    "still to come after the deadline round was public. ")


def _v2_rules(v1: str) -> str:
    """v1's rules text with the sentences about the round a seal names replaced by v2's (`_V2_DRAW_RULE`)."""
    start = v1.index("Each seal names a drand round")
    end = v1.index("A table that is over says so")
    return _v2_clock(v1[:start].replace("Tesseract (v1)", "Tesseract (v2)") + _V2_DRAW_RULE + v1[end:])


def _v2_clock(text: str) -> str:
    """A v1 text with v2's clock: its shorter default, and that a round is never cut short."""
    for old, new in (("`move_time_limit_s` (default 600) per phase,", "`move_time_limit_s` (default 300) per phase (a round is two, and always runs its whole clock: a table takes about 55 minutes at the default),"),
                     ("(default 600 s; a table sets 30-43200): a round is a seal and an open, about two phases.",
                      "(default 300 s; a table sets 30-43200): a round is two phases and always runs its whole clock, so a table takes about 55 minutes.")):
        text = text.replace(old, new)
    return text


@register_module
class TesseractModuleV2(TesseractModule):
    """Tesseract v2 (`emporia:tesseract:v2`): the same game, with a draw no relay time can move. v1's round for a table
    where a seat sealed nothing came from the seal deadline (the relay's recorded times), and a seat could open after
    its round's draw was public. Here every phase ends at a drand round fixed by the rules (`round_deadlines`), a round's
    draw is the round after the opens' deadline, the same whoever acted: `flow` reads nothing the relay wrote for a draw
    (B-TURN-5, B-TURN-6). A table of v1 plays as 2.1.2 plays it, and v1 is not offered by default any more
    (`EMPORIA_GAMES=default,tesseract-v1` lists it): a 2.1.2 client cannot play v2. Its seals name no round, so it declares no draw per turn (`DRAWS.turn`)."""

    MODULE_TYPE = GAME_ID_V2
    OFFERED_BY_DEFAULT = True       # the default list offers v2 as `tesseract`: v1 is taken out of it (2.1.3)
    OFFER_NAME = ""
    NO_NEW_TABLES_FROM = None       # (v1's rule is not inherited)
    NEWER_RULES = ""
    DRAWS = Draws(table=[Public("opening"), Hidden("target")], words={"last_round": "the round before"})
    RULES = _v2_rules(TesseractModule.RULES)
    HOW_TO_PLAY = _v2_clock(TesseractModule.HOW_TO_PLAY)
    #: no 2.1.2 client plays v2, so an act with no witness is not an older client's: the relay refuses it and a record
    #: that holds one FAILs (B-WITNESS-7)
    WITNESS_REQUIRED = True

    def witness_named(self, data: dict[str, Any], chain: list[dict[str, Any]]) -> dict[int, int]:
        """v2 (B-WITNESS-3, B-TURN-6): a seal and an open of round `e` name the round `e`'s pulses are drawn from
        (`round_deadlines`, from the round before it and the move limit: signed data alone), so an act that says it
        had read that round is no honest act. Nothing the relay wrote is read."""
        try:
            last, limit = int((data.get("rand") or {}).get("round") or 0), int(data["move_time_limit_s"])
        except (KeyError, TypeError, ValueError):
            return {}
        draw: dict[int, int] = {}
        for e in range(1, EPOCHS + 1):
            last = round_deadlines(last, limit)[2]
            draw[e] = last
        out: dict[int, int] = {}
        for i, entry in enumerate(chain):
            pl = entry.get("payload") if isinstance(entry, dict) else None
            ep = pl.get("epoch") if isinstance(pl, dict) else None
            if entry.get("action") in ("seal", "open") and isinstance(ep, int) and not isinstance(ep, bool) and ep in draw:
                out[i] = draw[ep]
        return out
