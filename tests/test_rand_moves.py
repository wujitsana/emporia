"""The beacon client core (`emporia.rand_moves`): each decision as a table of inputs to outputs.

No relay, no network, no file: the secret record is a dict in memory, the signature a string that says what was
signed, the clock a number. What a create and a join carry, the signed set, the kept note, the round a move names,
the wait for a gate and when a move is refused are decided here once, for the tools, the SDK and Tesseract's client
(`tests/test_beacon_one_path.py` holds the three to it)."""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime

import pytest

from emporia import rand, rand_client, rand_game, rand_moves, round_gate, turn_witness, wire
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules

T = 1_800_000_000.0
SID, ME = "sess_core", "me"
DICE, SPILLWAY, BLOTTO, SERVICE = ("emporia:liars-dice:v1", "emporia:spillway:v1", "emporia:blotto:v2",
                                   "emporia:service:v1")
STOP = rand_client.stop_message("a commitment was changed")
VOID = {"round": 9, "void": "late_commit", "do": "submit_action(session_id, 'void', {'reason': 'late_commit'}) NOW"}
WAIT = {"round": 9, "wait_s": 4.5, "note": "the draw is made when this drand round is published; moves wait for it"}
CLEAN = {"round": 9, "dice": [2, 5]}


class Kept:
    """A secret record as the tools keep it, in memory. `store()` opens it; `opened` counts how often."""

    def __init__(self, rec: dict | None = None):
        self.rec, self.opened = dict(rec or {}), 0

    def __call__(self):
        self.opened += 1
        return contextlib.nullcontext(self.rec)


class Signs:
    """A signature that says what was signed; `made` lists them in order."""

    def __init__(self):
        self.made: list[tuple] = []

    def __call__(self, kind: str, *args) -> str:
        self.made.append((kind, *args))
        return f"{kind}({', '.join(str(a) for a in args)})"


def cls(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]


def commit_of(seat: int, tag: str, rnd: int = 1000) -> dict:
    return {"seat": seat, "stable_id": f"st-{tag}", "hash": tag * 32, "beacon_round": rnd, "at": "t", "signature": "sig"}


def table(game: str, commits: dict, players: int = 3) -> dict:
    """A table still filling, as a join reads it: the commitments are in the config."""
    seated = sorted(commits, key=lambda p: commits[p]["seat"])
    return {"session_id": SID, "module_type": game, "status": "waiting", "participants": seated,
            "config": {"players": players, "rand": {"scope": SID, "commits": commits}}, "state": {"data": {}}}


def served(game: str, data: dict | None = None) -> dict:
    return {"session_id": SID, "module_type": game, "status": "active", "participants": ["x", ME], "step_number": 2,
            "state": {"data": data or {}}}


def never() -> str:
    raise AssertionError("the draw check is not asked for this move")


# ── which games enter with a commitment ──────────────────────────────────────────────────────────────────────

def test_a_game_enters_with_a_commitment_by_its_module_here_or_else_by_the_relays_row():
    assert rand_moves.commits(cls(DICE)) is True and rand_moves.commits(cls(BLOTTO)) is False
    rows = [{"module_type": "acme:far:v1", "uses_rand": True}, {"module_type": "acme:near:v1", "uses_rand": False},
            {"module_type": "acme:odd:v1", "uses_rand": "yes"}, "not a row"]
    assert rand_moves.commits(None, "acme:far:v1", rows) is True
    assert rand_moves.commits(None, "acme:near:v1", rows) is False
    assert rand_moves.commits(None, "acme:odd:v1", rows) is False, "only a plain true counts"
    assert rand_moves.commits(None, "acme:unlisted:v1", rows) is False and rand_moves.commits(None, "x") is False
    assert rand_moves.commits(cls(BLOTTO), DICE, [{"module_type": DICE, "uses_rand": True}]) is False, \
        "the module installed here answers before any row"


# ── a create ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_create_for_a_commit_game_carries_the_commitment_and_the_signed_empty_set():
    kept, sign = Kept(), Signs()
    out = rand_moves.create_extras(cls(DICE), {"players": 3}, SID, ME, T, kept, sign, with_commit=True)
    assert set(out) == {"rand_commit", "rand_seen"}, "no settings are changed for a game that names no creation round"
    commit, rec = out["rand_commit"], kept.rec
    assert commit["beacon_round"] == round_gate.name("commit", T) == rand.round_at(T) + rand.CLIENT_LEAD_ROUNDS
    assert commit["at"] == datetime.fromtimestamp(T, UTC).isoformat()
    assert commit["hash"] == rand.commit_hash(bytes.fromhex(rec["s"]), bytes.fromhex(rec["nonce"])) == rec["hash"]
    assert "s" not in commit and "nonce" not in commit, "the secret stays in the record"
    assert rec["seat"] == 0 and rec["beacon_round"] == commit["beacon_round"]
    seen = rand.seen_hash([], 0)
    assert out["rand_seen"] == {"seen": seen, "signature": f"rand-seen({SID}, {ME}, 0, {commit['hash']}, {seen})"}
    assert rec["seen"] == seen and rec["bound"] == {} and rec["open_at"] == T, "the table is still open: noted"
    assert sign.made == [("rand-commit", SID, ME, 0, commit["hash"], commit["beacon_round"], commit["at"]),
                         ("rand-seen", SID, ME, 0, commit["hash"], seen)]
    assert commit["signature"] == f"rand-commit({SID}, {ME}, 0, {commit['hash']}, {commit['beacon_round']}, {commit['at']})"
    assert "seen_all_at" not in rec, "the creator has not seen every commitment"


def test_a_create_for_a_dealt_game_names_the_weights_round_and_keeps_no_secret():
    kept, sign = Kept(), Signs()
    out = rand_moves.create_extras(cls(BLOTTO), {"dealt": True, "rounds": 1}, SID, ME, T, kept, sign,
                                   with_commit=False)
    assert out == {"config": {"dealt": True, "rounds": 1, "weights_round": round_gate.name("weights", T)}}
    assert kept.opened == 0 and sign.made == [], "a public draw: no secret record, nothing signed"


@pytest.mark.parametrize("game, config, named", [
    (BLOTTO, {"dealt": True}, True),                          # dealt Blotto: its module has a creation round
    (BLOTTO, {}, False),                                      # a plain Blotto game
    (BLOTTO, {"dealt": False}, False),
    (BLOTTO, {"dealt": True, "weights_round": 77}, False),    # a round the creator named is left alone
    (SPILLWAY, {"dealt": True}, False),                       # a game with commitments takes no creation draw
    (SERVICE, {"dealt": True}, False),                        # nor does a service
    (None, {"dealt": True}, True),                            # not installed here: its settings' word, the relay decides
    (None, {}, False),
    (None, None, False),
])
def test_the_creation_round_is_the_modules_word_never_whether_it_keeps_commitments(game, config, named):
    module = cls(game) if game else None
    want = round_gate.name("weights", T) if named else None
    assert rand_moves.creation_round(module, config, T) == want
    out = rand_moves.create_extras(module, config, SID, ME, T, Kept(), Signs(), with_commit=False)
    assert out == ({"config": {**(config or {}), "weights_round": want}} if named else {})


def test_a_create_for_a_plain_game_carries_nothing_and_opens_no_record():
    kept, sign = Kept(), Signs()
    assert rand_moves.create_extras(cls(SERVICE), {"description": "x"}, SID, ME, T, kept, sign, with_commit=False) == {}
    assert rand_moves.create_extras(None, None, SID, ME, T, kept, sign, with_commit=False) == {}
    assert kept.opened == 0 and sign.made == []


def test_a_commitment_alone_is_made_and_kept_the_same_way():
    kept, sign = Kept(), Signs()
    commit = rand_moves.commit(SID, ME, 2, T, kept, sign)
    assert commit["beacon_round"] == round_gate.name("commit", T) and kept.rec["seat"] == 2
    assert kept.rec["hash"] == commit["hash"] and rand_client.reveal_payload(kept.rec)
    assert sign.made == [("rand-commit", SID, ME, 2, commit["hash"], commit["beacon_round"], commit["at"])]


# ── a join ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_join_takes_the_next_seat_signs_the_seats_before_it_and_keeps_what_it_signed():
    kept, sign = Kept({"left": "from an earlier attempt"}), Signs()
    commits = {"x": commit_of(0, "ab")}
    plan = rand_moves.join_plan(table(DICE, commits), SID, ME, T, kept, sign, with_commit=True)
    assert isinstance(plan, rand_moves.Join) and plan.committed and set(plan.body) == {"rand_commit", "rand_seen"}
    assert plan.before == {"left": "from an earlier attempt"}, "the record as it was, for a join the relay refuses"
    seen = rand.seen_hash(commits.values(), 1)
    commit, rec = plan.body["rand_commit"], kept.rec
    assert plan.body["rand_seen"]["seen"] == seen == rec["seen"] != rand.seen_hash([], 1)
    assert rec["seat"] == 1 and rec["bound"] == {"x": ["ab" * 32, 1000]}
    assert sign.made == [("rand-commit", SID, ME, 1, commit["hash"], commit["beacon_round"], commit["at"]),
                         ("rand-seen", SID, ME, 1, commit["hash"], seen)]
    assert rec["open_at"] == T and "seen_all_at" not in rec, "a seat is still open after this one (three players)"


def test_the_last_to_join_has_seen_every_commitment_at_the_join():
    kept = Kept()
    plan = rand_moves.join_plan(table(DICE, {"x": commit_of(0, "ab")}, players=2), SID, ME, T, kept, Signs(),
                                with_commit=True)
    assert plan.committed and kept.rec["seen_all_at"] == T and "open_at" not in kept.rec
    assert plan.before == {}, "nothing was kept before: a refused join leaves nothing behind"


def test_a_join_that_sees_a_changed_set_is_refused_and_nothing_is_signed():
    """A seat already listed signed a set that is not the commitments listed before it: every client would refuse
    the game, so nothing is committed, signed or sent."""
    kept, sign = Kept({"kept": "as it was"}), Signs()
    commits = {"x": commit_of(0, "ab"), "y": {**commit_of(1, "cd"), "seen": "5a" * 32}}
    plan = rand_moves.join_plan(table(DICE, commits), SID, ME, T, kept, sign, with_commit=True)
    assert isinstance(plan, rand_moves.Refusal)
    assert plan.why.startswith("not joined: y signed a different set") and plan.why.endswith(". Nothing was sent")
    assert sign.made == [] and kept.opened == 0 and kept.rec == {"kept": "as it was"}
    # the same table with the set y really saw is joined
    commits["y"]["seen"] = rand.seen_hash(commits.values(), 1)
    assert isinstance(rand_moves.join_plan(table(DICE, commits), SID, ME, T, kept, sign, with_commit=True),
                      rand_moves.Join)


def test_a_join_of_a_game_without_commitments_carries_nothing():
    kept, sign = Kept(), Signs()
    for session in (served(SERVICE), {}, None):
        plan = rand_moves.join_plan(session, SID, ME, T, kept, sign, with_commit=False)
        assert plan == rand_moves.Join({}) and not plan.committed and plan.before is None
    assert kept.opened == 0 and sign.made == []


def test_join_done_notes_a_relay_that_keeps_the_signed_set_and_never_fails_the_join():
    kept = Kept()
    commits = {"x": commit_of(0, "ab")}
    plan = rand_moves.join_plan(table(DICE, commits), SID, ME, T, kept, Signs(), with_commit=True)
    mine = {"seat": 1, "stable_id": ME, **plan.body["rand_commit"]}
    rand_moves.join_done(table(DICE, {**commits, ME: mine}), ME, kept)
    assert "kept" not in kept.rec, "a relay that shows no signed set is played as before"
    rand_moves.join_done(table(DICE, {**commits, ME: {**mine, "seen": plan.body["rand_seen"]["seen"]}}), ME, kept)
    assert kept.rec["kept"] is True
    rand_moves.join_done("not an answer", ME, Kept())

    def broken():
        raise OSError("the record cannot be opened")
    rand_moves.join_done({}, ME, broken)          # a note about the game: the game itself is entered


def test_join_undone_puts_the_record_back_and_join_refused_says_when_the_table_changed():
    kept = Kept({"s": "old"})
    plan = rand_moves.join_plan(table(DICE, {"x": commit_of(0, "ab")}), SID, ME, T, kept, Signs(), with_commit=True)
    assert kept.rec["s"] != "old"
    made = dict(kept.rec)
    rand_moves.join_undone(plan.before, kept)
    # the record is as it was, except that the secret of the commitment the join signed is kept under its hash
    # (B-WITHHOLD-4): a join whose answer was lost may still have been taken. So the game it was signed for stays noted
    assert {k: v for k, v in kept.rec.items() if k not in (rand_client.SPARE, turn_witness.GAME)} == {"s": "old"}
    assert kept.rec[turn_witness.GAME] == DICE
    assert kept.rec[rand_client.SPARE] == {made["hash"]: made}
    untouched = Kept({"s": "mine"})
    rand_moves.join_undone(None, untouched)
    assert untouched.opened == 0 and untouched.rec == {"s": "mine"}, "nothing was written: nothing to put back"
    changed = {"detail": {"code": wire.ERR_TABLE_CHANGED, "message": "the table changed"}}
    assert rand_moves.join_refused(409, changed) == rand_client.TABLE_CHANGED
    assert rand_moves.join_refused(400, changed) == "" and rand_moves.join_refused(409, {"detail": "no"}) == ""
    assert rand_moves.join_refused(409, "not json") == "" and rand_moves.join_refused(200, {}) == ""


# ── the wait for a gate ──────────────────────────────────────────────────────────────────────────────────────

def gate(due_in: float | None, ready: bool = False) -> dict:
    data: dict = {"gate_ready": ready}
    if due_in is not None:
        data["gate_at"] = datetime.fromtimestamp(T + due_in, UTC).isoformat()
    return served(SPILLWAY, data)


MAX, POLL = rand_game.GATE_WAIT_MAX_S, rand_game.GATE_POLL_S


@pytest.mark.parametrize("session, waited, ready, want", [
    (served(SPILLWAY), 0.0, None, rand_moves.GO),                       # no gate in the state: nothing to wait for
    ({}, 0.0, None, rand_moves.GO),
    (gate(5, ready=True), 0.0, None, rand_moves.GO),                    # the gate is drawn
    (gate(12), 0.0, None, rand_moves.Wait(12.0)),                       # due in 12 s: wait for it
    (gate(0.4), 0.0, None, rand_moves.Wait(POLL)),                      # never a shorter sleep than one poll
    (gate(-3), 0.0, None, rand_moves.Wait(POLL)),                       # past, and the relay has not stored it yet
    (gate(MAX + 5), 0.0, None, rand_moves.GO),                          # too far off: the plain refusal speaks
    (gate(None), 0.0, None, rand_moves.GO),                             # not ready and no time given: not waited for
    (gate(3), 18.0, None, rand_moves.Wait(2.0)),                        # the wait ends at the limit, not after it
    (gate(3), MAX, None, rand_moves.GIVE_UP),                           # giving up at GATE_WAIT_MAX_S
    (gate(3), MAX + 1.5, None, rand_moves.GIVE_UP),
    (gate(12), 0.0, True, rand_moves.GO),                               # the caller's own reading of the state wins
    (served(SPILLWAY), 0.0, False, rand_moves.Wait(POLL)),              # Tesseract's board not ready: poll
    (served(SPILLWAY), MAX - 0.5, False, rand_moves.Wait(0.5)),
    (served(SPILLWAY), MAX, False, rand_moves.GIVE_UP),
])
def test_one_step_of_the_wait_for_a_draw(session, waited, ready, want):
    assert rand_moves.gate_step(session, waited, T, ready) == want


def test_a_gate_that_never_comes_is_waited_for_exactly_the_limit():
    """The loop every client runs, with a clock the sleeps move: the gate is always 3 s away."""
    now, started, slept = T, T, []
    while isinstance(step := rand_moves.gate_step(
            served(SPILLWAY, {"gate_ready": False, "gate_at": datetime.fromtimestamp(now + 3, UTC).isoformat()}),
            now - started, now), rand_moves.Wait):
        slept.append(step.seconds)
        now += step.seconds
    assert step == rand_moves.GIVE_UP and sum(slept) == pytest.approx(MAX) and len(slept) == 7


# ── a move ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_drawn_move_names_its_round_and_the_agent_types_only_its_choice():
    asked: list[int] = []

    def clean() -> str:
        asked.append(1)
        return ""
    plan = rand_moves.move_plan(served(SPILLWAY, {"rand": {"round": 5}, "moves": []}), "drop", {"channel": 3}, T,
                                Kept(), cls=cls(SPILLWAY), check=clean)
    assert plan == rand_moves.Move({"channel": 3, "round": round_gate.name("turn", T, after=5)}) and asked == [1]
    later = rand_moves.move_plan(served(SPILLWAY, {"rand": {"round": 5}, "moves": [{"round": 10 ** 9}]}), "drop",
                                 {"channel": 3}, T, Kept(), cls=cls(SPILLWAY), check=clean)
    assert later.payload["round"] == 10 ** 9 + 1, "later than the round the last move named"
    offered = rand_moves.move_plan(
        served(SPILLWAY, {"rand": {"round": 5}, "moves": [], "name_round": rand.client_turn_round(T) + 9}), "drop",
        {"channel": 3}, T, Kept(), cls=cls(SPILLWAY), check=clean)
    assert offered.payload["round"] == rand.client_turn_round(T) + 9, "no earlier than the round the relay offers"
    named = rand_moves.move_plan(served(SPILLWAY, {"rand": {"round": 5}}), "drop", {"channel": 3, "round": 42}, T,
                                 Kept(), cls=cls(SPILLWAY), check=clean)
    assert named.payload == {"channel": 3, "round": 42}, "a round the caller named is left alone"
    assert len(asked) == 4, "the draw check is asked once for each move"


@pytest.mark.parametrize("view, why", [
    (STOP, STOP["error"]),                                              # an untrusted draw: STOP
    (VOID, "this game is not fair to play: " + VOID["do"]),             # a table to void
    (WAIT, f"nothing is dealt yet: {WAIT['note']} (about 4.5 s)"),      # a move that must wait for the draw
])
def test_a_move_is_refused_on_a_draw_that_is_not_safe_or_not_made(view, why):
    module = cls(DICE)
    kept = Kept({"s": "aa" * 32, "nonce": "bb" * 32})
    plan = rand_moves.move_plan(served(DICE), "bid", {"quantity": 2, "face": 3}, T, kept, cls=module,
                                check=lambda: rand_client.may_move(module, "bid", lambda: view))
    assert plan == rand_moves.Refusal(why) and kept.opened == 0, "nothing is read from the secret for a refused move"


def test_a_move_on_a_clean_view_goes_and_a_wait_the_caller_made_itself_is_not_asked_about_again():
    module = cls(DICE)
    go = rand_moves.move_plan(served(DICE), "bid", {"quantity": 2, "face": 3}, T, Kept(), cls=module,
                              check=lambda: rand_client.may_move(module, "bid", lambda: CLEAN))
    assert go == rand_moves.Move({"quantity": 2, "face": 3})
    waited = rand_moves.move_plan(served(DICE), "bid", {"quantity": 2, "face": 3}, T, Kept(), cls=module,
                                  check=lambda: rand_client.may_move(module, "bid", lambda: WAIT, wait=False))
    assert isinstance(waited, rand_moves.Move)


def test_the_secrets_reveal_carries_the_kept_secret_and_asks_nothing_else():
    kept = Kept({"s": "aa" * 32, "nonce": "bb" * 32, "seat": 1, "hash": "h"})
    signed = lambda rec: ""      # the end is shown by signed moves (`signed_end`; tests/test_beacon_signed_end.py)
    plan = rand_moves.move_plan(served(DICE), "reveal", {}, T, kept, cls=cls(DICE), check=never, ended=signed)
    assert plan == rand_moves.Move({"s": "aa" * 32, "nonce": "bb" * 32}) and kept.opened == 1
    assert rand_moves.move_plan(served(DICE), "reveal", None, T, kept, cls=cls(DICE), check=never, ended=signed).payload == \
        {"s": "aa" * 32, "nonce": "bb" * 32}
    # no secret on this machine: the payload goes as it was typed, and the relay answers
    assert rand_moves.move_plan(served(DICE), "reveal", {}, T, Kept(), cls=cls(DICE), check=never) == rand_moves.Move({})


def test_a_sealed_bids_reveal_and_a_plain_games_reveal_are_moves_like_any_other():
    asked: list[str] = []

    def clean() -> str:
        asked.append("asked")
        return ""
    kept = Kept({"s": "aa" * 32, "nonce": "bb" * 32})
    bid = {"move": 120, "nonce": "cc" * 16}
    auction = cls("emporia:cv-auction:v1")
    assert rand_moves.move_plan(served(auction.MODULE_TYPE), "reveal", bid, T, kept, cls=auction, check=clean) == \
        rand_moves.Move(bid), "a reveal that carries its move is not the secret's"
    assert rand_moves.move_plan(served(SERVICE), "reveal", {}, T, kept, cls=cls(SERVICE), check=clean) == \
        rand_moves.Move({}), "a game without commitments has no secret to reveal"
    assert asked == ["asked", "asked"] and kept.opened == 0


def test_a_game_known_only_by_its_declared_row_gets_its_round_filled_and_any_other_payload_is_left_alone():
    data = {"rand": {"round": 5}, "moves": [{"round": 10 ** 9}]}
    session = served("vendor:gate-game:v1", data)
    drawn = rand_moves.move_plan(session, "drop", {"channel": 1}, T, Kept(), cls=None, check=lambda: "",
                                 row={"name": "drop", "verb": "act", "draw": True})
    assert drawn == rand_moves.Move({"channel": 1, "round": 10 ** 9 + 1})
    typed = {"channel": 1}
    for row in ({"name": "drop", "verb": "act"}, None):
        plan = rand_moves.move_plan(session, "drop", typed, T, Kept(), cls=None, check=lambda: "", row=row)
        assert plan.payload is typed, "nothing declared to fill: the payload goes as it was typed"
    assert rand_moves.move_plan(session, "drop", None, T, Kept(), cls=None, check=lambda: "").payload is None
    assert rand_moves.turn_round({"channel": 3}, {"rand": {"round": 5}}, T)["round"] == round_gate.name("turn", T, after=5)
    assert rand_moves.turn_round({"channel": 3, "round": 9}, {}, 0) == {"channel": 3, "round": 9}
    assert rand_moves.turn_round("not a payload", {}, T) == "not a payload"
