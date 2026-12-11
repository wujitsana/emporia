"""Property tests of the beacon (2.1.3) over seeded random schedules: no new dependency, `random.Random` with a fixed seed.

A schedule is a list of choices drawn from a seed: the seats join at random moments, the seats move and reveal in a random
order, the beacon is late (the test chain withholds a round for a while), this machine's clock runs behind by up to one
round (inside the bound the relay allows, B-CLOCK-5), a seat holds back its secret, a seat of a Tesseract table seals
nothing. Every game plays under the real round rules on the test beacon. The invariants:

* an honest schedule reads ok in `verify_game`, `verify_line` and `scripts/verify_beacon.py` (the script reads dealt
  Blotto as unverified: it has no commitment signature to check there), or reads "unverified" for the one reason the
  spec gives, asserted exactly: a round the relay could not read (the void, B-LOST-2), a Tesseract round that closed with
  a seat that sealed nothing (B-TURN-5), a clock end the rules do not decide;
* nothing is served before its round is published (B-ROUND-5): at every step of every schedule, and while a round is
  withheld, what the relay serves holds no signature of an unpublished round and no draw computed from one;
* the record check never raises on a mutated record (B-VERIFY-5), and no mutation of a field a draw or a result rests on
  reads ok (a seeded fuzz: deletions, type swaps, wrong lengths, nearby values);
* every act of an honest schedule carries a witness and the schedule's seats read the table when each move lands (the
  `move_landed` notice, modeled in `tests/beacon_chain.py: Table.notice`, whose first sight `turn_witness.note` keeps), so
  the honest record reads ok in every drawing game (B-WITNESS-1, B-WITNESS-3); and no single-field forgery of one act's
  witness, signed again by that act's own player, reads ok (B-WITNESS-2, B-WITNESS-7).

Knobs (the run time follows them): `SCHEDULE_SEEDS` (each seed plays every game once), `FUZZ_N` (mutations per game).
"""

from __future__ import annotations

import copy
import random
from collections.abc import Callable
from typing import Any

import pytest

from emporia import beacon_game, rand, rand_game, turn_witness
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests import test_beacon_contract as C
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon

SCHEDULE_SEEDS = (3, 17)
FUZZ_N = 40
FUZZ_SEED = 1211
WITNESS_FUZZ_N = 10


# ── the schedule's moves ────────────────────────────────────────────────────────────────────────────────────


def _open(t: BC.Table, rng: random.Random) -> None:
    """`Table.open` with a random moment between one join and the next (a few seconds: the table stays open)."""
    made = t.tool(t.agents[0], "challenge", t.game.module_type, config=dict(t.game.config))
    assert made.get("success") is True, made
    t.sid = made["session_id"]
    for a in t.agents[1:]:
        t.chain.advance(rng.uniform(0, 4))
        got = t.tool(a, "join_session", t.sid)
        assert got.get("success") is True, got


def _tess_step(t: BC.Table, rng: random.Random, silent: set[str]) -> bool | None:
    """Every seat that is not silent seals, then opens, each in a random order of the seats."""
    order = list(t.agents)
    rng.shuffle(order)
    for p in order:
        if p not in silent and "sealed" in t.tool(p, "commit_move", t.sid, {"push": {}}, BC.WHY):
            return True
    for p in order:
        if p in silent:
            continue
        got = t.tool(p, "reveal_move", t.sid, BC.WHY)
        if "opened" in got or "revealed" in got:
            return True
        t.last = got
    return None


def _step(t: BC.Table, s: dict[str, Any], rng: random.Random, silent: set[str]) -> bool | None:
    d = BC.data_of(s)
    kind = t.game.module_type
    if kind in (F.DICE, F.BARGAIN) and d.get("ended"):                 # the reveals come in a random order
        todo = BC._unrevealed(t, d)
        return t.move(rng.choice(todo), "submit_action", t.sid, "reveal", {}, BC.WHY) if todo else None
    if kind in F.TESS:
        return _tess_step(t, rng, silent)
    return t.game.step(t, s)


def _served_before_round(rl: C.Relay, t: BC.Table) -> list[str]:
    """What the relay serves of a draw whose round is not published: nothing. Each signature the served state stores
    must be of a published round, and the draws computed from the game's own round (an opening, field weights) are not
    there while that round is not."""
    found = []
    for a in t.agents:
        d = BC.data_of(rl.raw(t.sid, a))
        r = d.get("rand") or {}
        own = r.get("round") or d.get("weights_round")
        stored = ([int(own)] if own and r.get("beacon_sig") else []) + [int(k) for k in (r.get("beacons") or {})]
        found += [f"{a} is served a signature of round {n}, which is not published" for n in stored
                  if not t.chain.published(n)]
        drawn = [k for k in ("opening", "weights", "published") if d.get(k)]
        if own and drawn and not t.chain.published(int(own)):
            found.append(f"{a} is served {drawn} before round {own} is published")
    return found


def _run(rl: C.Relay, t: BC.Table, rng: random.Random, leaks: list[str], silent: frozenset[str] | set[str] = frozenset()) -> dict:
    """Play the table to its end by the schedule, looking at what the relay serves before every move."""
    waits = 0
    for _ in range(900):
        s = t.state()
        leaks += _served_before_round(rl, t)
        if BC.over(s):
            return s
        done = _step(t, s, rng, set(silent))
        if done:
            waits = 0
            continue
        waits += 1
        assert waits < (60 if silent else 12), f"{t.game.module_type}: the schedule is stuck: {t.last}"
        if silent and waits % 4 == 3:        # the seats that did seal wait out the move clock of the one that did not
            d = BC.data_of(s)
            t.chain.advance(max(int(d.get("move_time_limit_s") or 600), int(d.get("reveal_window_s") or 600)) + 30)
            t.sweep()
        else:
            t.wait()
    raise AssertionError(f"{t.game.module_type}: not over after 900 steps: {t.last}")


def _readings(rl: C.Relay, t: BC.Table, monkeypatch, capsys) -> dict[str, F.Reading]:
    played = F.played_from(rl, t)
    return F.read_all(played.record, played.line, played, monkeypatch, capsys)


# ── honest schedules read ok, and nothing is served early ───────────────────────────────────────────────────


@pytest.mark.parametrize("seed", SCHEDULE_SEEDS)
@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_honest_schedule_reads_ok_in_every_reader_and_serves_nothing_before_its_round(
        relay, monkeypatch, capsys, module_type, seed):  # noqa: F811
    """B-ROUND-5, B-VERIFY-1: seats join at random moments, move and reveal in a random order, the table's round
    is late by a random time on one seed in two, and this machine's clock runs up to one round behind. The finished game
    reads ok in `verify_game`, `verify_line` and the script (dealt Blotto reads unverified in the script: it has no
    commitment signature to check), and at no step did the relay serve a signature or a draw of an unpublished round."""
    rng = random.Random(f"{module_type}:{seed}")
    chain = relay.chain
    chain.lag = rng.uniform(0.0, rand.PERIOD_S - 0.5)
    t = relay.table(BC.GAMES[module_type])
    _open(t, rng)
    leaks = _served_before_round(relay, t)
    late = rng.random() < 0.5
    if late:
        rnd = t.round()
        chain.withhold(rnd, until=rand.round_time(rnd) + rng.uniform(5.0, 60.0))
    t.deal()
    leaks += _served_before_round(relay, t)
    end = _run(relay, t, rng, leaks)
    assert end["status"] == "completed", (module_type, seed, end.get("status"))
    assert not leaks, leaks[:4]
    got = _readings(relay, t, monkeypatch, capsys)
    assert all(turn_witness.of(e) for e in F.played_from(relay, t).record["log"] if "step_number" in e), \
        "an act of the schedule carries no witness"
    assert got["game"].verdict == F.OK, (module_type, seed, late, got["game"].why)
    assert got["line"].verdict == F.OK, (module_type, seed, late, got["line"].why)
    assert got["script"].verdict in ((F.OK, F.UNVERIFIED) if module_type == F.BLOTTO else (F.OK,)), got["script"].why


@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_round_the_beacon_withholds_is_served_nowhere_until_it_is_published(relay, module_type):  # noqa: F811
    """B-ROUND-5: with the table's round withheld by the test chain (long past its time) the relay serves no signature of
    it and no draw computed from it, to any seat; once the chain publishes it, the same reads are allowed."""
    t = relay.table(BC.GAMES[module_type]).open()
    rnd = C._table_round(relay.raw(t.sid, t.agents[0]))
    relay.chain.withhold(rnd)
    relay.chain.to_round(rnd, after=rand.PERIOD_S * 8)
    t.sweep()
    assert not relay.chain.published(rnd)
    assert _served_before_round(relay, t) == []
    for a in t.agents:
        t.view(a)                         # a seat reading the table makes the relay look the round up: it is not there
    t.sweep()
    assert _served_before_round(relay, t) == []
    relay.chain.release()
    relay.chain.advance(rand.PERIOD_S * 2)
    t.sweep()
    assert relay.chain.published(rnd)
    assert _served_before_round(relay, t) == []


# ── a round that is lost, a secret held back, a seat that is silent ─────────────────────────────────────────

_LOST_WHY = {F.BLOTTO: "was needed: nothing was drawn"}      # dealt Blotto names its round at creation: no commitments


@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_lost_round_reads_unverified_for_the_reason_the_spec_gives_never_ok_never_fail(
        relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-LOST-2, B-VERIFY-2: the table's round is withheld for good; after the give-up time the relay ends the game as a
    void. `verify_game` reads "unverified" and its `rand` finding says why (the relay could not read the round: its word,
    for the games that commit; nothing was drawn, for dealt Blotto); the exported line is never ok and never a failure;
    the script says the game has drawn nothing (exit 2) or that it is unverified (exit 3), never ok and never a failure."""
    if module_type in (F.BARGAIN, F.AUCTION):
        # The hands of these two come from a round the players read themselves; the relay needs it only to settle
        # (B-HOLD-5), so a table is held and voided for it once the play has ended and the reveals are in. The relay
        # alone is blind here (the players read drand): play to the reveals, then wait out the give-up time.
        from emporia.routes import beacon as beacon_route
        monkeypatch.setattr(beacon_route, "signature", lambda rnd: None)
        t = relay.table(BC.GAMES[module_type]).open().deal()
        t.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
        for p in BC._unrevealed(t, BC.data_of(t.state())):
            assert t.move(p, "submit_action", t.sid, "reveal", {}, BC.WHY), t.last
        assert relay.raw(t.sid, t.agents[0])["status"] == "active", "the relay waits for the round it cannot read"
        relay.chain.advance(rand_game.BEACON_GIVE_UP_S + 120.0)
    else:
        t = relay.table(BC.GAMES[module_type]).open()
        rnd = C._table_round(relay.raw(t.sid, t.agents[0]))
        relay.chain.withhold(rnd)
        relay.chain.to_round(rnd, after=rand_game.BEACON_GIVE_UP_S + 120.0)
    relay.sweep()
    relay.sweep()
    assert relay.raw(t.sid, t.agents[0])["status"] == "completed", "a round out of reach for good ends the game"
    got = _readings(relay, t, monkeypatch, capsys)
    assert got["game"].verdict == F.UNVERIFIED, got["game"].why
    assert _LOST_WHY.get(module_type, "could not read") in got["game"].why, got["game"].why
    assert got["line"].verdict in (F.UNVERIFIED, F.UNREADABLE), got["line"].why
    assert got["script"].verdict in (F.UNREADABLE, F.UNVERIFIED), got["script"].why


@pytest.mark.parametrize("module_type", [F.DICE, F.BARGAIN])
def test_a_secret_held_back_ends_the_game_on_the_clock_and_never_reads_as_a_failure(relay, monkeypatch, capsys,  # noqa: F811
                                                                                   module_type):
    """Every move is made, then some seats (a random strict subset, none at all, or all but
    one) never reveal their secret; the relay's sweep ends the game when the reveal window closes. The record never reads
    FAIL (an end the clock decided is the relay's word, so "unverified" is allowed; ok is, too, when every finding
    held)."""
    rng = random.Random(f"held:{module_type}")
    t = relay.table(BC.GAMES[module_type]).open().deal()
    s = t.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
    d = BC.data_of(s)
    assert d.get("ended"), "the table did not reach its reveals"
    keep = rng.randrange(0, len(t.agents))
    for p in rng.sample(t.agents, keep):
        assert t.move(p, "submit_action", t.sid, "reveal", {}, BC.WHY), t.last
    relay.chain.advance(max(0.0, rand.to_ts(d["reveal_by"]) - relay.chain.true()) + 60.0)
    relay.sweep()
    relay.sweep()
    assert BC.over(t.state()), "the reveal window closed and the game is not over"
    played = F.played_from(relay, t)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert got["game"].verdict in (F.OK, F.UNVERIFIED), got["game"].why
    assert got["line"].verdict in (F.OK, F.UNVERIFIED), got["line"].why
    assert got["script"].verdict in (F.OK, F.UNVERIFIED), got["script"].why


def _clock_of_the_table(f: F.Forge) -> None:
    """The relay-written times a silent Tesseract round's drand round is computed from, moved by 30 seconds."""
    moved = 0
    for s in f.sides:
        d = s.data
        if "phase_started_at" in d:
            d["phase_started_at"] = F.shifted(d["phase_started_at"], 30)
            moved += 1
        wait = d.get("beacon_wait")
        if isinstance(wait, dict):
            for k, v in list(wait.items()):
                wait[k] = F.shifted(v, 30) if isinstance(v, str) else v + 30
    if not moved:
        raise F.Cannot("the state carries no phase start to move")


def test_a_seat_that_seals_nothing_reads_unverified_for_the_relays_clock_and_a_moved_clock_is_never_ok(
        relay, monkeypatch, capsys):  # noqa: F811
    """H1 (planned for 2.1.4), B-VERIFY-2: one seat of a Tesseract table seals nothing, so its rounds close on the
    clock, and the drand round of a round with a silent seat comes from the relay's recorded times. The honest record reads
    "unverified" in all three readers with that reason, never ok and never a failure; with the relay's times moved (the
    attack of H1) and everything derived from them recomputed, no reader says ok."""
    rng = random.Random("silent-seat")
    t = relay.table(BC.GAMES[F.TESSERACT]).open().deal()
    silent = {t.agents[-1]}
    leaks: list[str] = []
    end = _run(relay, t, rng, leaks, silent)
    assert end["status"] == "completed" and not leaks, (end.get("status"), leaks[:4])
    played = F.played_from(relay, t)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert got["game"].verdict == F.UNVERIFIED, got["game"].why
    assert "sealed nothing" in got["game"].why, got["game"].why
    assert got["line"].verdict == F.UNVERIFIED and "sealed nothing" in got["line"].why, got["line"].why
    assert got["script"].verdict == F.UNVERIFIED and "sealed nothing" in got["script"].why, got["script"].why
    try:
        forged = F.forge(played, relay.chain, F.Field("relay_clock", _clock_of_the_table))
    except F.Cannot as why:
        pytest.skip(str(why))
    assert F.changed(played, forged)
    moved = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    assert moved["game"].verdict != F.OK and moved["line"].verdict != F.OK, (moved["game"].why, moved["line"].why)
    assert moved["script"].verdict != F.OK, moved["script"].why


# ── the record check never raises, and a changed draw or result is never ok ─────────────────────────────────


def _mirror(path: tuple) -> tuple | None:
    """The same leaf in the other copy of the commitments (the signed one in `config`, the state's)."""
    if path[:4] == ("session", "config", "rand", "commits"):
        return ("session", "state", "data", "rand", "commits", *path[4:])
    if path[:5] == ("session", "state", "data", "rand", "commits"):
        return ("session", "config", "rand", "commits", *path[5:])
    return None


@pytest.mark.parametrize("module_type", F.GAMES)
def test_the_record_check_never_raises_on_a_mutated_record_and_never_reads_ok_for_a_changed_draw_or_result(
        relay, module_type):  # noqa: F811
    """B-VERIFY-5, B-ZERO-1: `FUZZ_N` seeded mutations of the honest record: a field taken out, replaced by another type
    (None, text, a list, a dict, a number), cut or lengthened, or moved to a nearby value; two in three on a field a draw
    or a result rests on (`tests/beacon_forgery.py: decisive`), in the other places of the session too. `check_record` and
    `verify_game` never raise, and a mutated decisive field never reads ok (the commitments are changed in both copies
    half the time, so the checks past the copy comparison are reached)."""
    played = F.honest(relay, module_type)
    record = played.record
    module = F.module_of(module_type)
    rng = random.Random(f"{FUZZ_SEED}:{module_type}")
    paths = [p for p in F.walk(record) if p[0] in ("session", "relay_verdict")]
    decisive = [p for p in paths if F.decisive(p, module_type)]
    assert decisive, f"{module_type}: no decisive field in the record: the fuzz would test nothing"
    raised: list[str] = []
    ok: list[str] = []
    for _ in range(FUZZ_N):
        path = rng.choice(decisive if rng.random() < 0.67 else paths)
        taken_out = rng.random() < 0.25
        value = F.mutate(F.get(record, path), rng)

        def apply(rec: dict, where: tuple, taken_out: bool = taken_out, value: Any = value) -> dict:
            return F.without(rec, where) if taken_out else F.with_value(rec, where, value)
        mutated = apply(record, path)
        if (mirror := _mirror(path)) is not None and rng.random() < 0.5:
            mutated = apply(mutated, mirror)
        try:
            beacon_game.check_record(module, mutated["session"], mutated["public_keys"], mutated["relay_verdict"],
                                     mutated["log"])
        except Exception as exc:  # noqa: BLE001 - what the test looks for
            raised.append(f"check_record {path}: {type(exc).__name__}: {exc}")
        reading = F.read_game(mutated)
        if reading.verdict == F.RAISED:
            raised.append(f"verify_game {path}: {reading.why}")
        elif reading.verdict == F.OK and F.decisive(path, module_type) and not (taken_out and F.get(record, path) is None):
            ok.append(f"{path}")
    assert not raised, f"{module_type}: the checker raised on a mutated record: {raised[:5]}"
    assert not ok, f"{module_type}: a mutated field a draw or a result rests on reads ok: {ok[:5]}"


# ── a single field of one act's witness, forged by the relay with that act's player ────────────────────────────

_JUNK = (None, "x", [], {}, 0, -1, True, 1.5, "5a" * 32)      # none is a round, and none is the block before an act
_WITNESS_KINDS = ("prev", "seen", "sights", "extra", "removed", "not_a_dict")


def _witness_mutation(rng: random.Random) -> tuple[str, Callable[[F.Forge], None]]:
    """One seeded change of one field of one move's witness (a wrong `prev`, a `seen` that is no round, a sight of no
    block, an extra key, no witness, no object), the move signed again by its own player: its label and the field's edit."""
    kind, at, junk = rng.choice(_WITNESS_KINDS), rng.random(), rng.choice(_JUNK)

    def edit(f: F.Forge) -> None:
        f.rec["receipts"] = []
        for s in f.sides:
            moves = F.moves_of(s)
            e = moves[min(int(at * len(moves)), len(moves) - 1)]
            w = copy.deepcopy(turn_witness.of(e))
            payload = turn_witness.without(e["payload"])
            if kind == "removed":
                e["payload"] = payload
            else:
                if kind == "prev":
                    w["prev"] = junk
                elif kind == "seen":
                    w["seen"] = junk
                elif kind == "sights":
                    w["sights"] = junk if junk != {} else {"5a" * 32: w["seen"]}
                elif kind == "extra":
                    w["x"] = junk
                else:
                    w = junk
                e["payload"] = {**payload, turn_witness.KEY: w}
            F.resign_move(e, f.sid)
    return f"{kind}={junk!r}@{at:.2f}", edit


@pytest.mark.parametrize("module_type", F.GAMES)
def test_no_single_field_forgery_of_a_witness_reads_ok(relay, module_type):  # noqa: F811
    """B-WITNESS-2, B-WITNESS-7: `WITNESS_FUZZ_N` seeded forgeries of the honest game, each changing one field of one
    act's witness (or taking it out) and signing that act again as its own player: `verify_game` and `verify_line` never
    read ok and never raise (a witness a verifier cannot read is a failure, an act with none is unverified)."""
    played = F.honest(relay, module_type)
    rng = random.Random(f"witness-fuzz:{module_type}")
    bad: list[str] = []
    for _ in range(WITNESS_FUZZ_N):
        label, edit = _witness_mutation(rng)
        forged = F.forge(played, relay.chain, F.Field("witness_fuzz", edit, derive=False, results=False))
        for what, got in (("game", F.read_game(forged.rec)), ("line", F.read_line(forged.line))):
            if got.verdict in (F.OK, F.RAISED):
                bad.append(f"{label}: {what} {got.verdict} {got.why[:120]}")
    assert not bad, f"{module_type}: {bad[:4]}"
