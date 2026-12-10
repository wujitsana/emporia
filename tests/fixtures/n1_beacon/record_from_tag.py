"""Records the beacon-game states in this folder from the code of the previous release (the tag named in tests/previous_release.py), never from this
tree: `tests/test_beacon_review9.py` reads them with this tree's client checks, so "an earlier relay's game is played
with no STOP" is tested against what that relay really stores and serves.

Run it with the tag's `src` first on the path (not through pytest), from the repository root:

    mkdir -p "$DIR" && git archive "$(python -c 'from tests.previous_release import PREVIOUS_TAG as T; print(T)')" src/emporia | tar -x -C "$DIR"
    PYTHONPATH="$DIR/src" EMPORIA_NO_DOTENV=1 .venv/bin/python tests/fixtures/n1_beacon/record_from_tag.py "$DIR/src"

Each game is played through the tag's module (`validate_action`, `apply_action`, `with_beacon`), with the tag's real
round rules, on a clock this script sets. A snapshot is the session as that relay's read serves it at a time `at`:
the stored state with the module's `derived` view laid over it, after a JSON round trip. `read` marks a snapshot
whose view the relay drew from a round it had read for that answer and not stored yet. The drand signatures are the
suite's stand-ins (`conftest.fake_beacon_sig`): the draws depend on their bytes alone.

The players are honest clients of that release whose machine clocks run six seconds slow: each names the round five
ahead of its own clock, which is three ahead of the relay's, the nearest round the relay takes.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SID = "sess_n1_beacon"
D = 5_000_000                     # the game's own round
SLOW_S = 6                        # how far behind every player's machine clock runs
sys.path.append(str(HERE.parents[2]))        # the repository root, after the tag's own `src` (for `tests`)
from tests.previous_release import PREVIOUS_TAG as TAG


def sig(rnd: int) -> str:
    return hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]


def main(tag_src: str) -> None:
    import emporia
    assert Path(emporia.__file__).resolve().is_relative_to(Path(tag_src).resolve()), \
        f"this must run on the tag's code, not {emporia.__file__}"
    from emporia import commit_reveal, rand, rand_game
    from emporia.module_sdk import SessionAction
    from emporia.modules import blotto as blotto_module
    BlottoV2Module = getattr(blotto_module, "BlottoV2Module", None) or blotto_module.BlottoModule   # renamed in 2.1.2
    from emporia.modules.spillway import SpillwayModule
    from emporia.modules.tesseract import TesseractModule

    clock = {"now": float(rand.round_time(D) + 1)}
    rand_game.now = lambda: datetime.fromtimestamp(clock["now"], UTC)

    class Game:
        def __init__(self, mod, players, config=None):
            self.mod, self.players, self.snaps = mod, players, []
            commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": D - i, "seat": i, "at": "x", "signature": "y"}
                       for i, p in enumerate(players)}
            self.config = {**(config or {}), "rand": {"scope": SID, "commits": commits}}
            clock["now"] = float(rand.round_time(D) + 1)
            self.state = mod.with_beacon(mod.initial_state(players, self.config), D, sig(D))

        def act(self, who, kind, payload):
            action = SessionAction(agent_id=who, action_type=kind, payload=payload,
                                   timestamp=rand_game.now().isoformat())
            ok, why = self.mod.validate_action(self.state, action)
            assert ok, (who, kind, payload, why)
            result = self.mod.apply_action(self.state, action)
            assert result.success, (who, kind, payload, result)
            self.state = result.new_state

        def snap(self, note, read=()):
            shown = self.state
            for rnd in read:
                shown = self.mod.with_beacon(shown, rnd, sig(rnd))
            data = json.loads(json.dumps({**self.state.data, **self.mod.derived(shown.data)}))
            self.snaps.append({"note": note, "at": clock["now"], "read": list(read), "session": {
                "session_id": SID, "module_type": self.mod.MODULE_TYPE, "participants": list(self.players),
                "status": "active", "config": json.loads(json.dumps(self.config)),
                "state": {"data": data, "metadata": json.loads(json.dumps(self.state.metadata))}}})
            return data

        def store(self, rnd):
            self.state = self.mod.with_beacon(self.state, rnd, sig(rnd))

    def write(name, game, **more):
        out = {"recorded_from": TAG, "by": "tests/fixtures/n1_beacon/record_from_tag.py", "session_id": SID,
               "game_round": D, "players_clock_slow_s": SLOW_S, **more, "snapshots": game.snaps}
        (HERE / f"{name}.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
        print(name, len(game.snaps), "snapshots")

    # ── Spillway: four drops, each by a player whose clock is slow, each named at the relay's minimum lead ──
    g = Game(SpillwayModule(), ["a", "b"])
    data = g.snap("the opening: the first mover's turn is open")
    for n in range(1, 5):
        mover = data["to_move"]
        clock["now"] += 1                                         # the mover drops a second after the last read
        payload = g.mod.fill_move("drop", {"channel": data["open"][0]}, g.state.data, clock["now"] - SLOW_S)
        assert payload["round"] == rand.round_at(clock["now"]) + rand.MIN_TURN_LEAD_ROUNDS, "the nearest round taken"
        g.act(mover, "drop", payload)
        clock["now"] += 0.5
        g.snap(f"move {n} made: its gate round is not published yet")
        clock["now"] = float(rand.round_time(payload["round"]) + 1)
        g.snap(f"move {n}'s gate drawn for this answer, the round not stored yet", read=[payload["round"]])
        g.store(payload["round"])
        data = g.snap(f"move {n}'s gate round stored: the next turn is open")
    write("spillway", g)

    # ── Tesseract: one round of three, sealed by every seat, opened, drawn ────────────────────────────────
    g = Game(TesseractModule(), ["a", "b", "c"], config={"players": 3})
    g.snap("round 1: nobody has sealed")
    moves = {p: {"push": {"XY>X": 2 + i}} for i, p in enumerate(g.players)}
    nonce = "ab" * 16
    named = []
    for who, wait in (("a", 2.0), ("c", 1.0), ("b", 1.0)):
        if who == "b":
            clock["now"] += 0.5
            g.snap("round 1: a and c have sealed, b has not")
            clock["now"] -= 0.5
        clock["now"] += wait
        payload = g.mod.fill_move("seal", {"commitment": commit_reveal.commitment(moves[who], nonce), "epoch": 1},
                                  g.state.data, clock["now"] - SLOW_S)
        assert payload["round"] == rand.round_at(clock["now"]) + rand.MIN_TURN_LEAD_ROUNDS, "the nearest round taken"
        named.append(payload["round"])
        g.act(who, "seal", payload)
    r1 = max(named)
    clock["now"] += 0.5
    g.snap("round 1: every seat has sealed, nobody has opened")
    for who in g.players:
        clock["now"] += 0.5
        g.act(who, "open", {"move": moves[who], "nonce": nonce, "epoch": 1})
    g.snap("round 1: every seat has opened, its drand round is not published yet")
    clock["now"] = float(rand.round_time(r1) + 1)
    g.snap("round 1 resolved for this answer, its drand round not stored yet", read=[r1])
    g.store(r1)
    g.snap("round 1's drand round stored: round 2 is open to seal")
    write("tesseract", g, round_1=r1)

    # ── dealt Blotto: the field weights, from a round named at creation ───────────────────────────────────
    mod = BlottoV2Module()            # the type this tree still runs (emporia:blotto:v2)
    w = D + 40
    config = {"dealt": True, "weights_round": w, "rand": {"scope": SID}}
    g = Game.__new__(Game)
    g.mod, g.players, g.snaps, g.config = mod, ["a", "b"], [], config
    clock["now"] = float(rand.round_time(w) - 60)
    g.state = mod.initial_state(g.players, config)
    g.snap("created: the weights round is not published yet")
    clock["now"] = float(rand.round_time(w) + 1)
    g.snap("the weights drawn for this answer, the round not stored yet", read=[w])
    g.store(w)
    g.snap("the weights round stored")
    write("blotto_dealt", g, weights_round=w)


if __name__ == "__main__":
    main(sys.argv[1])
