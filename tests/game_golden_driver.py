"""Plays seeded games through each module's own `initial_state` / `validate_action` / `apply_action` with a fixed
clock, for tests/test_game_golden.py (F-C "before").

What is recorded for a game: the hash of `state.data` after the opening and after each action (the beacon rounds
the relay would fetch are stored with a fake signature, as the relay's `_with_beacon` does), and the outcome
`is_terminal` gives at the end. The clock is fixed and moves only by the driver, so no timing depends on the run.
One game in four stops early, the clock jumps a day past every limit, and the next move is offered: what the
module refuses with, and how `is_terminal` ends it, are recorded too.

Nothing here is a strong player: each bot picks legal moves at random from the game's seed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from emporia import calls, commit_reveal, rand, rand_game
from emporia.module_sdk import (
    SessionAction,
    SessionState,
    get_interaction_module,
    load_bundled_modules,
)

CLOCK0 = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
JUMP_S = 200_000
STEP_S = 20
GAMES = 20
STEP_CAP = 400

#: file name (fixtures/game_golden/<file>.json) -> the module types its python module registers
FILES = {
    "bargain": ["emporia:bargain:v2"],
    "blotto": ["emporia:blotto:v2"],
    "code_review": ["emporia:code-review:v1"],
    "cv_auction": ["emporia:cv-auction:v1"],
    "liars_dice": ["emporia:liars-dice:v1"],
    "measure": ["emporia:measure:v1"],
    "research": ["emporia:research:v1"],
    "service": ["emporia:service:v1"],
    "spillway": ["emporia:spillway:v1"],
    "spillway_v2": ["emporia:spillway:v2"],
    "tesseract": ["emporia:tesseract:v1"],
    "tesseract_v2": ["emporia:tesseract:v2"],
    "two_thirds": ["emporia:two-thirds:v2"],
}


#: The client's turn lead and the relay's lost-round wait the golden games were recorded with
#: (`rand.CLIENT_TURN_LEAD_ROUNDS` and `rand_game.BEACON_GIVE_UP_S` then): policy, not the rules being compared.
RECORDED_TURN_LEAD = 5
RECORDED_GIVE_UP_S = 6 * 3600


def fake_sig(rnd: int) -> str:
    return hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]


class Clock:
    def __init__(self) -> None:
        self.t = CLOCK0

    def advance(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=seconds)

    def advance_to(self, ts: float) -> None:
        if ts > self.t.timestamp():
            self.t = datetime.fromtimestamp(ts, UTC)


@contextlib.contextmanager
def fixed_clock(clock: Clock):
    """`datetime.now()` in every emporia module that imports `datetime`, and `rand_game.now`, read `clock`."""
    from emporia import rand_game

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.t.timestamp(), tz or UTC)

    load_bundled_modules()
    patched: list[tuple[Any, str, Any]] = []
    for name, mod in list(sys.modules.items()):
        if mod is not None and name.startswith("emporia") and getattr(mod, "datetime", None) is datetime:
            patched.append((mod, "datetime", datetime))
            mod.datetime = FakeDatetime
    patched.append((rand_game, "now", rand_game.now))
    rand_game.now = lambda: FakeDatetime.fromtimestamp(clock.t.timestamp(), UTC)
    # the golden games were recorded with a turn named 5 rounds ahead (the lead before 2.1.3's 20): the same moves name
    # the same rounds, so what is compared is the rules, not the client's lead
    patched.append((rand, "CLIENT_TURN_LEAD_ROUNDS", rand.CLIENT_TURN_LEAD_ROUNDS))
    rand.CLIENT_TURN_LEAD_ROUNDS = RECORDED_TURN_LEAD
    # and with a lost round given up after 6 hours (2.1.3's B-LOST-1 waits 72): the day's jump still finds it lost
    patched.append((rand_game, "BEACON_GIVE_UP_S", rand_game.BEACON_GIVE_UP_S))
    rand_game.BEACON_GIVE_UP_S = RECORDED_GIVE_UP_S
    try:
        yield
    finally:
        for mod, attr, old in patched:
            setattr(mod, attr, old)


def state_hash(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()[:16]


class Table:
    """One game in progress: the state, the clock, the secrets of a rand game, and what has been recorded."""

    def __init__(self, module_type: str, players: list[str], config: dict[str, Any], seed: int, rng: random.Random,
                 clock: Clock, *, rand_game: bool = False, dealt_round: bool = False) -> None:
        self.mt, self.players, self.rng, self.clock = module_type, players, rng, clock
        self.mod = get_interaction_module(module_type)
        self.mem: dict[Any, Any] = {}
        self.secrets: dict[str, tuple[str, str]] = {}
        cfg = dict(config)
        scope = f"golden:{module_type}:{seed}"
        base_round = rand.round_at(CLOCK0.timestamp()) - 200
        if rand_game:
            commits = {}
            for i, p in enumerate(players):
                s, nonce = rng.randbytes(32).hex(), rng.randbytes(32).hex()
                self.secrets[p] = (s, nonce)
                first = self.mod.committed_secret(bytes.fromhex(s)) if getattr(self.mod, "COMMIT_CHAIN", 0) else bytes.fromhex(s)
                commits[p] = {"hash": rand.commit_hash(first, bytes.fromhex(nonce)),
                              "beacon_round": base_round + i}
            cfg["rand"] = {"scope": scope, "commits": commits}
        if dealt_round:
            cfg.update(dealt=True, weights_round=base_round, rand={"scope": scope})
        self.config = cfg
        self.state: SessionState = self.mod.initial_state(list(players), cfg)
        self.hashes: list[str] = []
        self._fill()
        self.hashes.append(state_hash(self.state.data))

    def _fill(self) -> None:
        """Store the beacon rounds the module names, as the relay's `_with_beacon` does."""
        for _ in range(12):
            rnd = self.mod.beacon_round(self.state)
            if rnd is None:
                return
            self.state = self.mod.with_beacon(self.state, rnd, fake_sig(rnd))
        raise AssertionError(f"{self.mt}: beacon_round keeps naming rounds")

    def action(self, agent: str, kind: str, payload: dict[str, Any]) -> SessionAction:
        return SessionAction(agent_id=agent, action_type=kind, payload=payload, timestamp=self.clock.t.isoformat())

    def act(self, agent: str, kind: str, payload: dict[str, Any], dt: float = 0.0) -> None:
        self.clock.advance(dt)
        action = self.action(agent, kind, payload)
        ok, why = self.mod.validate_action(self.state, action)
        assert ok, f"{self.mt} step {len(self.hashes)}: {agent} {kind} refused: {why}"
        res = self.mod.apply_action(self.state, action)
        assert res.success, f"{self.mt}: {kind} failed: {res.error}"
        self.state = res.new_state
        self._fill()
        self.hashes.append(state_hash(self.state.data))

    def seal(self, agent: str, move: Any, key: Any, *, call: bool | None = None, pct: int | None = None) -> str:
        """A commit-reveal commitment over `move`; the move and its nonce are kept under `key` for the reveal."""
        nonce = self.rng.randbytes(32).hex()
        self.mem[key] = (move, nonce, pct)
        return calls.commitment(move, pct, nonce) if call is not None else commit_reveal.commitment(move, nonce)

    def secret_payload(self, agent: str) -> dict[str, str]:
        s, nonce = self.secrets[agent]
        return {"s": s, "nonce": nonce}


# ── bots: `next(table, rng)` gives (agent, action_type, payload), or None when nothing is left to play ────────


def _composition(rng: random.Random, total: int, parts: int) -> list[int]:
    cuts = sorted(rng.randint(0, total) for _ in range(parts - 1))
    return [b - a for a, b in zip([0, *cuts], [*cuts, total], strict=True)]


def next_service(t: Table, rng: random.Random):
    st = t.state.data["status"]
    buyer, seller = t.state.data["buyer"], t.state.data["seller"]
    if st == "pending_acceptance":
        return seller, "accept", {}
    if st == "accepted":
        return seller, "deliver", {"deliverable": f"work {rng.randint(1, 99)}"}
    if st == "delivered":
        return (buyer, "confirm", {}) if t.mem["confirm"] else (buyer, "dispute", {"reason": "not what I asked"})
    return None


def next_code_review(t: Table, rng: random.Random):
    pending = t.state.data["pending_reviewers"]
    if not pending:
        return None
    who = pending[0]
    if rng.random() < 0.5:
        return who, "approve", {}
    return who, "submit_review", {"comments": f"note {rng.randint(1, 99)}", "approved": rng.random() < 0.5}


RESEARCH_STEPS = ["submit_literature", "propose_hypothesis", "submit_data", "analyze", "write_section", "peer_review",
                  "finalize"]


def next_research(t: Table, rng: random.Random):
    n = t.state.step_number
    if n >= t.mem["steps"]:
        return None
    return t.state.current_agent, RESEARCH_STEPS[n % len(RESEARCH_STEPS)], {"text": f"part {n}"}


def _commit_reveal_step(t: Table, rng: random.Random, agent: str, phase: str, key: Any, make_move, *,
                        calling: bool, first_move: bool):
    """The commit or reveal action of a commit-reveal game (`calling`: a :v2 type that may seal a call)."""
    if phase == "commit":
        called = calling and first_move and rng.random() < 0.5
        pct = rng.randint(1, 99) if called else None
        move = make_move()
        c = t.seal(agent, move, key, call=(called if calling else None), pct=pct)
        return agent, "commit", {"commitment": c, **({"called": called} if calling else {})}
    move, nonce, pct = t.mem[key]
    payload = {"move": move, "nonce": nonce}
    if calling and pct is not None:
        payload["call_pct"] = pct
    return agent, "reveal", payload


def next_blotto(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    me = t.state.current_agent
    return _commit_reveal_step(t, rng, me, d["phase"], (d["round"], me),
                               lambda: _composition(rng, d["troops"], d["battlefields"]),
                               calling=bool(t.mod.CALLS), first_move=d["round"] == 1)


def next_picks(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0] or not d["pending"]:
        return None
    me = rng.choice(d["pending"])
    lo, hi = t.mod.pick_range(d)
    calling = bool(t.mod.CALLS)
    return _commit_reveal_step(t, rng, me, d["phase"], (me,), lambda: rng.randint(lo, hi), calling=calling,
                               first_move=True)


def _order_of(t: Table) -> list[str]:
    return t.mod._order(t.state.data, t.state.metadata["participants"])


def next_liars_dice(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    if d["ended"]:
        todo = [p for p in t.players if p not in d["rand"]["reveals"] and p != t.mem.get("refuser")]
        if not todo:
            return None
        who = rng.choice(todo)
        return who, "reveal", t.secret_payload(who)
    order = _order_of(t)
    mover = order[len(d["bids"]) % len(order)]
    bids = d["bids"]
    if bids and (rng.random() < 0.3 or len(bids) >= d["max_bids"]):
        return mover, "liar", {}
    q, f = (bids[-1]["quantity"], bids[-1]["face"]) if bids else (1, 0)
    for _ in range(40):
        nq, nf = (q, f + 1) if f < 6 and rng.random() < 0.5 else (q + rng.randint(0, 1), rng.randint(1, 6))
        if not t.mod.move_problem(d, {"quantity": nq, "face": nf}):
            return mover, "bid", {"quantity": nq, "face": nf}
    return mover, "liar", {}


def next_bargain(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    if d["ended"]:
        todo = [p for p in t.players if p not in d["rand"]["reveals"] and p != t.mem.get("refuser")]
        return (todo[0], "reveal", t.secret_payload(todo[0])) if todo else None
    me = t.state.current_agent
    offers = d["offers"]
    if offers and len(offers) >= d["max_offers"]:
        return me, rng.choice(["accept", "decline"]), {}
    if offers and rng.random() < 0.35:
        return me, "accept", {}
    keep = {g: rng.randint(0, n) for g, n in d["pool"].items()}
    payload: dict[str, Any] = {"keep": keep}
    if rng.random() < 0.5:
        payload["claim"] = {g: rng.randint(0, 10) for g in d["pool"]}
    return me, "offer", payload


def next_cv_auction(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0] or not d["pending"]:
        return None
    if d["ended"]:
        todo = [p for p in d["pending"] if p != t.mem.get("refuser")]
        if not todo:
            return None
        who = rng.choice(todo)
        return who, "reveal", t.secret_payload(who)
    me = rng.choice(d["pending"])
    if d["phase"] == "commit":
        bid = rng.randint(0, 60)
        nonce = rng.randbytes(32).hex()
        t.mem[(me, "bid")] = (bid, nonce)
        return me, "commit", {"commitment": commit_reveal.commitment(bid, nonce)}
    bid, nonce = t.mem[(me, "bid")]
    return me, "reveal", {"move": bid, "nonce": nonce}


def next_measure(t: Table, rng: random.Random):
    d = t.state.data
    if t.mod.is_terminal(t.state)[0] or not d["pending"]:
        return None
    me, turn = rng.choice(d["pending"]), d["round"]
    if d["phase"] == "commit":
        move = {"clue": rng.choice(["a ticking clock", "a paper lantern", "the last train"])} if turn < 4 else {}
        if turn > 1:
            move.update(guess=rng.randint(1, 100), why="a hunch")
        nonce = rng.randbytes(32).hex()
        t.mem[(me, turn)] = (move, nonce)
        return me, "commit", {"commitment": commit_reveal.commitment(move, nonce), "round": turn}
    move, nonce = t.mem[(me, turn)]
    s, joined = t.secrets[me]
    return me, "reveal", t.mod.with_link({"move": move, "nonce": nonce, "round": turn}, d, {"s": s, "nonce": joined})


def next_spillway(t: Table, rng: random.Random):
    from emporia.modules import spillway as S
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    view = S._view(d)
    if view is None or view["to_move"] is None or not view["open"]:
        return None
    payload = t.mod.fill_move("drop", {"channel": rng.choice(view["open"])}, d, t.clock.t.timestamp())
    return view["to_move"], "drop", payload


def next_tesseract(t: Table, rng: random.Random):
    from emporia.modules import tesseract as T
    from emporia.modules import tesseract_core as core
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    fl = T.flow(d, t.clock.t.timestamp())
    ph, e = fl["phase"], fl["epoch"]
    if ph in ("seal", "open"):
        t.clock.advance_to(fl["opens_at"] + 1)
    pending = list(fl["pending"])
    if not pending:
        return None
    me = rng.choice(pending)
    if ph == "seal":
        ids = core.channel_ids()
        chans = rng.sample(range(len(ids)), T.RULES_SET.push_channels)
        left, push = T.RULES_SET.push_budget, {}
        for n in chans:
            if left <= 0:
                break
            a = rng.randint(1, min(left, T.RULES_SET.unit_cap))
            push[ids[n]] = a if rng.random() < 0.5 else -a
            left -= a
        move = {"push": push}
        nonce = rng.randbytes(32).hex()
        t.mem[(e, me)] = (move, nonce)
        if T.is_v2(d):          # a v2 seal names no round: the rules fix it
            return me, "seal", {"commitment": commit_reveal.commitment(move, nonce), "epoch": e}
        rnd = max(rand.client_turn_round(t.clock.t.timestamp()), int(fl["last_round"]) + 1)
        return me, "seal", {"commitment": commit_reveal.commitment(move, nonce), "round": rnd, "epoch": e}
    if ph == "open":
        move, nonce = t.mem[(e, me)]
        return me, "open", {"move": move, "nonce": nonce, "epoch": e}
    return me, "reveal", t.secret_payload(me)


def next_tesseract_v2(t: Table, rng: random.Random):
    """v1's play: the v2 rules differ only in the seal, which `next_tesseract` leaves without a round."""
    return next_tesseract(t, rng)


def next_spillway_v2(t: Table, rng: random.Random):
    """A drop names the next gate's round (`fill_move`) and states the mover's own gate, which its secret gives
    (`private_gate`, as the client's `fill_private` does). After the play every seat reveals its secret. A seat that
    refuses to (`refuser`) or states a false gate (`liar`) forfeits."""
    from emporia.modules import spillway_v2 as V
    d = t.state.data
    if t.mod.is_terminal(t.state)[0]:
        return None
    if V.reveal_due(d):
        todo = [p for p in t.players if p not in d["rand"]["reveals"] and p != t.mem.get("refuser")]
        if not todo:
            return None
        who = rng.choice(todo)
        return who, "reveal", t.secret_payload(who)
    view = V._view(d)
    if view is None or view["to_move"] is None or not view["gate_ready"]:
        return None
    me = view["to_move"]
    free = view["free"]
    gate = None
    if view["needs_gate"]:
        s, _ = t.secrets[me]
        gate = V.private_gate(d["rand"]["scope"], d["seats"].index(me), view["n"],
                              rand_game.stored_sig(d, view["gate_round"]), bytes.fromhex(s), free)
        if me == t.mem.get("liar") and rng.random() < 0.5:
            gate = rng.choice([c for c in free if c != gate])
    channel = rng.choice([c for c in free if c != gate])
    payload = t.mod.fill_move("drop", {"channel": channel}, d, t.clock.t.timestamp())
    return me, "drop", {**payload, "gate": gate}


# ── one seeded game of a module type ──────────────────────────────────────────────────────────────────────────


def _rng(module_type: str, seed: int) -> random.Random:
    return random.Random(f"golden:{module_type}:{seed}")


def _names(n: int) -> list[str]:
    return [f"agent-{chr(97 + i)}" for i in range(n)]


def setup(module_type: str, seed: int, rng: random.Random, clock: Clock) -> tuple[Table, Any]:
    """The table and its bot for a module type. Settings are drawn from the seed."""
    short = module_type.split(":")[1]
    mk = lambda players, cfg, **kw: Table(module_type, players, cfg, seed, rng, clock, **kw)
    if short == "service":
        t = mk(_names(2), {"description": "a job", "deadline_hours": rng.choice([1, 24])})
        t.mem["confirm"] = rng.random() < 0.6
        return t, next_service
    if short == "code-review":
        return mk(_names(rng.randint(2, 4)), {"repository": "r", "pr_number": seed, "files": {"a.py": "x"}}), next_code_review
    if short == "research":
        t = mk(_names(rng.randint(2, 4)), {"topic": "t", "hypothesis": "h"})
        t.mem["steps"] = rng.randint(4, 12)
        return t, next_research
    if short == "blotto":
        cfg = {"battlefields": rng.randint(3, 5), "troops": rng.choice([10, 50, 100]), "rounds": rng.randint(1, 3)}
        dealt = module_type.endswith(":v2") and seed % 3 == 1
        return mk(_names(2), cfg, dealt_round=dealt), next_blotto
    if short == "two-thirds":
        cfg = {"players": rng.randint(3, 6)}
        return mk(_names(cfg["players"]), cfg), next_picks
    if short == "liars-dice":
        cfg = {"players": rng.randint(2, 4), "dice": rng.randint(2, 5), "max_bids": rng.randint(4, 12),
               "ones_wild": rng.random() < 0.5}
        t = mk(_names(cfg["players"]), cfg, rand_game=True)
        if seed % 5 == 2:
            t.mem["refuser"] = t.players[-1]
        return t, next_liars_dice
    if short == "measure":
        return mk(_names(2), {}, rand_game=True), next_measure
    if short == "bargain":
        t = mk(_names(2), {"max_offers": rng.randint(2, 6)}, rand_game=True)
        if seed % 5 == 2:
            t.mem["refuser"] = t.players[-1]
        return t, next_bargain
    if short == "cv-auction":
        cfg = {"players": rng.randint(3, 5), "spread": rng.randint(5, 20)}
        t = mk(_names(cfg["players"]), cfg, rand_game=True)
        if seed % 5 == 2:
            t.mem["refuser"] = t.players[-1]
        return t, next_cv_auction
    if short == "spillway":
        t = mk(_names(2), {"drops": rng.randint(4, 10)}, rand_game=True)
        if not module_type.endswith(":v2"):
            return t, next_spillway
        if seed % 5 == 2:
            t.mem["refuser"] = t.players[-1]
        elif seed % 5 == 4:
            t.mem["liar"] = t.players[rng.randint(0, 1)]
        return t, next_spillway_v2
    if short == "tesseract":
        cfg = {"players": rng.randint(3, 5), "practice": seed % 2 == 0}
        return mk(_names(cfg["players"]), cfg, rand_game=True), \
            (next_tesseract_v2 if module_type.endswith(":v2") else next_tesseract)
    raise KeyError(module_type)


def outcome_of(t: Table) -> dict[str, Any]:
    over, res = t.mod.is_terminal(t.state)
    blob = json.dumps(res, sort_keys=True, separators=(",", ":"), default=str)
    return {"over": over, "winner": res.get("winner"), "outcome_type": res.get("outcome_type"),
            "termination": res.get("termination") or res.get("status"),
            "hash": hashlib.sha256(blob.encode()).hexdigest()[:16]}


def play(module_type: str, seed: int) -> dict[str, Any]:
    """One seeded game, start to end (or stopped early and let run out of time when `seed % 4 == 3`)."""
    rng = _rng(module_type, seed)
    clock = Clock()
    with fixed_clock(clock):
        t, bot = setup(module_type, seed, rng, clock)
        stop_after = rng.randint(1, 12) if seed % 4 == 3 else None
        steps = 0
        while steps < STEP_CAP:
            if stop_after is not None and steps >= stop_after:
                break
            clock.advance(STEP_S)       # a bot reads the clock (a move names the drand round after now)
            move = bot(t, rng)
            if move is None:
                break
            t.act(*move)
            steps += 1
        late = None
        if stop_after is not None and steps >= stop_after:
            clock.advance(JUMP_S)
            move = bot(t, rng)
            if move is not None:
                ok, why = t.mod.validate_action(t.state, t.action(*move))
                late = {"move": move[1], "ok": ok, "why": why}
        elif not outcome_of(t)["over"]:
            clock.advance(JUMP_S)       # a reveal nobody made, a clock nobody beat: the game runs out
        return {"seed": seed, "steps": steps, "hashes": t.hashes, "outcome": outcome_of(t), "late": late}


def play_all(module_type: str) -> list[dict[str, Any]]:
    return [play(module_type, seed) for seed in range(GAMES)]
