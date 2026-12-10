"""A player's client checks what the relay serves of the beacon before it plays on it (beacon audit 12-09: M2, S6,
F3, F5): every stored signature a move depends on (`rand_client.checked_beacons`), the values drawn from them (a
Spillway gate, opening and first mover; Tesseract's opening, pulses and pull table; dealt Blotto's weights), the
scope every draw is bound to, and the seat.

`verify` checks the stored record after the game. A value served to one player during it shows nowhere else, so each
case here is a state that would verify and a view that is false. Pure: the games' own modules stand in for the
relay (a served session is the stored state with the module's `derived` view laid over it, as the read route does);
no network. Every test plays under the real round rules on the test beacon (`tests/beacon_chain.py`): its rounds
are the chain's, ahead of its clock, a signature is the chain's true one and the BLS check is the real one, and a
game's clock is the chain's, moved forward."""

from __future__ import annotations

import contextlib
import copy
import json

import pytest

from emporia import beacon, commit_reveal, rand, rand_client, tesseract_client
from emporia import rand_game
from emporia.module_sdk import SessionAction
from emporia.modules import blotto as BL
from emporia.modules import spillway as SP
from emporia.modules import tesseract as T
from tests import beacon_chain as BC

SID = "sess_served"
PLAYERS2, PLAYERS3 = ["a", "b"], ["a", "b", "c"]
#: Set for each test from the chain's clock (`_rounds`): the game's own round `D`, a hundred rounds ahead (a `Game`
#: moves the clock to it), the dealt weights' round `W`, already out (the relay stores and serves it), and the weights
#: the beacon gives for `W`.
D = W = 0
TRUE_WEIGHTS: list[int] = []

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def set_rounds(chain) -> None:
    """Set `D`, `W` and `TRUE_WEIGHTS` from `chain`'s clock (a test elsewhere that uses these helpers calls it)."""
    global D, W, TRUE_WEIGHTS
    D = chain.round() + 100
    W = chain.round() - 5
    TRUE_WEIGHTS = BL.weights_from(SID, 5, bytes.fromhex(chain.sig(W)))


@pytest.fixture(autouse=True)
def _rounds(beacon_chain):
    set_rounds(beacon_chain)


def _sig(rnd):
    """The test beacon's true signature of `rnd`."""
    return BC.active().sig(rnd)


def _fetch(rnd, base=None):
    return _sig(rnd)


def _only(*rounds):
    """A client that can read these rounds and no other."""
    return lambda rnd, base=None: _sig(rnd) if rnd in rounds else None


def _commit(rnd: int, seat: int) -> dict:
    return {"hash": f"{seat:02d}" * 32, "beacon_round": rnd, "seat": seat, "at": "x", "signature": "y"}


class Game:
    """A game as a relay holds and serves it, played through its module. Its clock (`now`) is the chain's: setting
    it moves the chain's clock forward, which every module reads."""

    def __init__(self, module, players, config=None, own=None, rnd=None):
        self.chain = BC.active()
        rnd = D if rnd is None else rnd
        self.mod, self.players, self.rnd = module, players, rnd
        self.now = rand.round_time(rnd) + 1
        self.commits = {p: _commit(rnd - i, i) for i, p in enumerate(players)}
        self.config = {**(config or {}), "rand": {"scope": SID, "commits": self.commits}}
        self.state = module.with_beacon(module.initial_state(players, self.config), rnd, (own or _sig)(rnd))

    @property
    def now(self) -> float:
        return self.chain.true()

    @now.setter
    def now(self, ts: float) -> None:
        self.chain.advance(ts - self.chain.true())

    def act(self, who: str, kind: str, payload: dict) -> None:
        self.state = self.mod.apply_action(
            self.state, SessionAction(agent_id=who, action_type=kind, payload=payload)).new_state

    def served(self, read=None) -> dict:
        """The session as a read serves it. `read`: {round: signature} the relay read for this answer only, so its
        view is drawn from rounds its stored state does not hold yet (a read stores nothing)."""
        shown = self.state
        for rnd, sig in (read or {}).items():
            shown = self.mod.with_beacon(shown, rnd, sig)
        view = self.mod.derived(rand_game.ruled(shown.data, shown.metadata))
        data = json.loads(json.dumps({**self.state.data, **view}))
        return {"session_id": SID, "module_type": self.mod.MODULE_TYPE, "participants": list(self.players),
                "status": "active", "config": json.loads(json.dumps(self.config)),
                "state": {"data": data, "metadata": json.loads(json.dumps(self.state.metadata))}}

    def rec(self, who: str) -> dict:
        return {"s": "11" * 32, "nonce": "22" * 32, "seat": self.players.index(who), "seen_all_at": self.now - 100}

    def view(self, sess: dict, who: str, fetch=_fetch, rec=None):
        """`(private view, the checked values, the secret record)` as `who`'s tools compute them."""
        checked: dict = {}
        rec = self.rec(who) if rec is None else rec
        view = rand_client.private_view(sess, who, rec, now=self.now, fetch=fetch, checked=checked)
        return view, checked, rec


FLAGS = {"error", "unsafe_draw", "unverified_draw", "void"}


# ── Spillway: the opening, the first mover, the gate ─────────────────────────────────────────────────────────


@pytest.fixture
def spill():
    return Game(SP.SpillwayModule(), PLAYERS2)


def test_an_honest_spillway_view_is_the_served_one_and_carries_no_flag(spill):
    sess = spill.served()
    view, checked, rec = spill.view(sess, "a")
    assert not FLAGS & set(view), view
    data = sess["state"]["data"]
    assert checked == {k: data[k] for k in ("opening", "board", "to_move", "gate", "gate_ready", "open")}
    assert (view["gate"], view["open"], view["to_move"]) == (data["gate"], data["open"], data["to_move"])
    assert rec["checked"] == {str(D): _sig(D)}, "the checked round is remembered in the secret record"


def test_a_false_served_gate_is_a_stop_and_the_tools_check_a_drop_against_the_true_one(spill):
    """F3: the relay shows A a gate on another channel; the stored record is honest and would verify."""
    honest = spill.served()["state"]["data"]
    true_gate, shown_gate = honest["gate"], honest["open"][0]
    sess = spill.served()
    sess["state"]["data"].update(gate=shown_gate, open=sorted({*honest["open"], true_gate} - {shown_gate}))
    mover = honest["to_move"]
    # what the tools would do on the served values alone: refuse the truly open channel "before anything is sent"
    assert "shut this turn" in spill.mod.move_problem(sess["state"]["data"], {"channel": shown_gate})
    view, checked, _ = spill.view(sess, mover)
    assert view["unsafe_draw"] == (f"this relay shows the gate on channel {shown_gate}, and drand round {D} puts it on "
                                   f"channel {true_gate}")
    assert view["error"].startswith("STOP, do not play this game: ")
    assert rand_client.move_refusal(view) == view["error"], "no drop is sent"
    rand_client.lay_checked(sess, checked)
    assert (sess["state"]["data"]["gate"], sess["state"]["data"]["open"]) == (true_gate, honest["open"])
    assert spill.mod.move_problem(sess["state"]["data"], {"channel": shown_gate}) == "", "the truly open channel"
    assert "shut this turn" in spill.mod.move_problem(sess["state"]["data"], {"channel": true_gate})


def test_a_false_opening_or_first_mover_is_a_stop(spill):
    sess = spill.served()
    first = sess["state"]["data"]["opening"]["first"]
    other = next(p for p in PLAYERS2 if p != first)
    sess["state"]["data"]["opening"]["first"] = other
    sess["state"]["data"]["to_move"] = other
    view, checked, _ = spill.view(sess, first)
    assert "opening or a first mover" in view["unsafe_draw"] and checked["to_move"] == first
    moved = spill.served()
    moved["state"]["data"]["opening"]["silt"][0][0] = moved["state"]["data"]["opening"]["silt"][0][0] % 6 + 1
    assert "opening or a first mover" in spill.view(moved, first)[0]["unsafe_draw"]


def test_a_false_signature_among_the_stored_beacons_is_a_stop(spill):
    """F3: the relay stores a false signature for a gate round; clients played on it until a later `verify`."""
    sess = spill.served()
    sess["state"]["data"]["rand"]["beacons"][str(D + 9)] = _sig(D + 10)
    view, _, rec = spill.view(sess, "a")
    assert view["unsafe_draw"] == (f"the signature this relay keeps for drand round {D + 9} is not the beacon's "
                                   "(checked against the pinned chain)")
    assert str(D + 9) not in rec["checked"]
    junk = spill.served()
    junk["state"]["data"]["rand"]["beacons"]["soon"] = _sig(D)
    assert "is not the beacon's" in spill.view(junk, "a")[0]["unsafe_draw"]


def test_a_stored_copy_of_the_games_round_that_is_not_the_clients_is_a_stop(spill):
    sess = spill.served()
    r = sess["state"]["data"]["rand"]
    r["beacon_sig"] = r["beacons"][str(D)] = _sig(D + 1)
    assert "is not the beacon's" in spill.view(sess, "a")[0]["unsafe_draw"]
    two = spill.served()
    two["state"]["data"]["rand"]["beacon_sig"] = _sig(D + 1)       # two copies that disagree
    assert spill.view(two, "a")[0]["unsafe_draw"] == f"this relay keeps two signatures for drand round {D}"
    other = spill.served()
    other["state"]["data"]["rand"]["round"] = D + 2
    assert "is not the one the commitments name" in spill.view(other, "a")[0]["unsafe_draw"]


def _one_drop(spill) -> tuple[str, int]:
    """The first mover drops; returns (the player now to move, the round the next gate is drawn from)."""
    data = spill.served()["state"]["data"]
    payload = spill.mod.fill_move("drop", {"channel": data["open"][0]}, spill.state.data, spill.now)
    spill.act(data["to_move"], "drop", payload)
    return next(p for p in PLAYERS2 if p != data["to_move"]), payload["round"]


def test_a_gate_shown_before_its_round_is_stored_is_drawn_from_the_round_as_the_client_reads_it(spill):
    """A read stores nothing: the relay draws the gate for its answer and the state it serves still lacks the round.
    The client reads the round itself (relay cache, then drand) and draws the same gate; it plays on no gate it
    cannot draw."""
    mover, gate_round = _one_drop(spill)
    spill.now = rand.round_time(gate_round) + 1          # the round is out, and the relay read it for this answer
    sess = spill.served(read={gate_round: _sig(gate_round)})
    data = sess["state"]["data"]
    assert data["gate_ready"] and str(gate_round) not in data["rand"]["beacons"]
    view, checked, rec = spill.view(sess, mover)
    assert not FLAGS & set(view) and (view["gate"], view["open"]) == (data["gate"], data["open"])
    assert rec["checked"][str(gate_round)] == _sig(gate_round)
    # a client that cannot read the round has no gate, and its tools say to wait instead of checking against the served one
    view, checked, _ = spill.view(sess, mover, fetch=_only(D))
    assert not FLAGS & set(view) and view["gate_ready"] is False and view["open"] == []
    rand_client.lay_checked(sess, checked)
    assert "not drawn yet" in spill.mod.move_problem(sess["state"]["data"], {"channel": 1})


def test_no_round_is_read_for_a_gate_the_relay_does_not_show_as_drawn(spill):
    mover, gate_round = _one_drop(spill)
    asked: list[int] = []

    def fetch(rnd, base=None):
        asked.append(rnd)
        return _sig(rnd)
    sess = spill.served()
    assert sess["state"]["data"]["gate_ready"] is False
    view, _, _ = spill.view(sess, mover, fetch=fetch)
    assert view["gate_ready"] is False and gate_round not in asked


def test_real_rounds_are_checked_by_bls_and_a_real_signature_of_another_round_is_refused():
    """The real rule, with the test beacon's true signatures and the real BLS check (the chain's key is the pinned
    one): a stored signature is taken because it verifies against the pinned chain, with nothing read from anywhere,
    and a signature that is not that round's is a STOP even when the client can read nothing to compare it with."""
    own, turn = D, D + 7
    real = {own: _sig(own), turn: _sig(turn)}
    game = Game(SP.SpillwayModule(), PLAYERS2, own=real.get, rnd=own)
    first = game.served()["state"]["data"]
    game.act(first["to_move"], "drop", {"channel": first["open"][0], "round": turn})
    game.now = rand.round_time(turn) + 1                 # the turn's round is out, and the relay stored it
    assert beacon.verify(own, real[own]) and not beacon.verify(turn, real[own]), "the BLS check is the real one here"
    game.state = game.mod.with_beacon(game.state, turn, real[turn])
    mover = next(p for p in PLAYERS2 if p != first["to_move"])
    asked: list[int] = []

    def fetch(rnd, base=None):
        asked.append(rnd)
        return real[own] if rnd == own else None
    sess = game.served()
    view, checked, rec = game.view(sess, mover, fetch=fetch)
    assert not FLAGS & set(view), view
    assert asked == [own], "only the game's own round is read; the stored turn round is verified where it stands"
    assert rec["checked"] == {str(own): real[own], str(turn): real[turn]}
    assert checked["gate"] == sess["state"]["data"]["gate"] is not None
    asked.clear()
    game.view(sess, mover, fetch=fetch, rec=rec)
    assert asked == [], "a checked round is checked once: the record remembers it"
    forged = game.served()
    forged["state"]["data"]["rand"]["beacons"][str(turn)] = real[own]       # a true signature, of another round
    stop, _, _ = game.view(forged, mover, fetch=fetch)
    assert stop["unsafe_draw"].startswith(f"the signature this relay keeps for drand round {turn} is not the beacon's")


# ── Tesseract: the opening, each round's pulses, the pull table ──────────────────────────────────────────────


@pytest.fixture
def tess():
    """A table of three after its first round: everyone sealed and opened, and the round's draw is published."""
    game = Game(T.TesseractModule(), PLAYERS3, config={"players": 3})
    game.r1 = rand.round_at(game.now) + 5
    moves = {p: {"push": {"XY>X": 2 + i}} for i, p in enumerate(PLAYERS3)}
    for p in PLAYERS3:
        game.act(p, "seal", {"commitment": commit_reveal.commitment(moves[p], "ab" * 16), "epoch": 1, "round": game.r1})
    for p in PLAYERS3:
        game.act(p, "open", {"move": moves[p], "nonce": "ab" * 16, "epoch": 1})
    game.now = rand.round_time(game.r1) + 1
    game.unread = copy.deepcopy(game.state)          # the state before the relay stored round 1's draw
    game.state = game.mod.with_beacon(game.state, game.r1, _sig(game.r1))
    return game


def test_an_honest_tesseract_board_is_the_served_one_and_carries_no_flag(tess):
    sess = tess.served()
    board = sess["state"]["data"]["board"]
    assert len(board["done"]) == 1 and board["ready"] and board["pull"]
    view, checked, rec = tess.view(sess, "b")
    assert not FLAGS & set(view), view
    assert checked == {"board": board}, "replayed here from the seals, the opens and the checked signatures"
    assert len(view["points"]) == 1 and view["best"]
    assert set(rec["checked"]) == {str(D), str(tess.r1)}


@pytest.mark.parametrize("change", ["pulses", "dark", "widths", "mix", "round", "opening"])
def test_a_tesseract_board_with_a_changed_draw_is_a_stop(tess, change):
    """F3 (4): the relay shows one player pulses, dark channels or an opening the beacon does not give."""
    sess = tess.served()
    board = sess["state"]["data"]["board"]
    if change == "opening":
        board["opening"]["widths"][0] += 1
    elif change == "pulses":
        board["done"][0]["pulses"][0][0] += 1
    elif change == "dark":
        board["done"][0]["dark"] = sorted({*board["done"][0]["dark"], "XY>X"} ^ {"XYZ>XY"})
    elif change == "round":
        board["done"][0]["round"] += 1
    else:
        board["done"][0][change][0] += 1
    view, checked, _ = tess.view(sess, "b")
    assert " not give" in view["unsafe_draw"] and view["error"].startswith("STOP, do not play this game: ")
    assert checked["board"]["done"] == tess.served()["state"]["data"]["board"]["done"], "the checked board is the true one"


def test_a_false_pull_table_is_replaced_by_the_one_computed_here(tess):
    sess = tess.served()
    true = copy.deepcopy(sess["state"]["data"]["board"]["pull"])
    sess["state"]["data"]["board"]["pull"]["XY>X"]["up"][0] += 500
    view, checked, _ = tess.view(sess, "b")
    assert not FLAGS & set(view) and checked["board"]["pull"] == true
    assert view["best"] == tess.view(tess.served(), "b")[0]["best"], "the advice is computed from the true table"


def test_a_round_shown_as_resolved_before_it_is_stored_is_read_by_the_client(tess):
    stored, tess.state = tess.state, tess.unread
    sess = tess.served(read={tess.r1: _sig(tess.r1)})
    board = sess["state"]["data"]["board"]
    assert len(board["done"]) == 1 and str(tess.r1) not in sess["state"]["data"]["rand"]["beacons"]
    view, checked, rec = tess.view(sess, "b")
    assert not FLAGS & set(view) and checked == {"board": board} and str(tess.r1) in rec["checked"]
    # a client that cannot read the round shows the board up to what it checked, and is not ready to seal on the rest
    view, checked, _ = tess.view(sess, "b", fetch=_only(D))
    own = checked["board"]
    assert not FLAGS & set(view) and own["done"] == [] and own["ready"] is False and own["unchecked"] is True
    assert own["need_round"] == tess.r1 and "pull" not in own and own["widths"] == board["opening"]["widths"]
    tess.state = stored


def _table(game, sess: dict, who: str, acted: list, fetch=_fetch):
    """Tesseract's client for `who` over one served session, with the private view its tools give it (the checked
    values laid over the session it reads, as `mcp_tools.sessions._rand_private` and the SDK do)."""
    def private(s: dict) -> dict:
        view, checked, _ = game.view(s, who, fetch=fetch)
        rand_client.lay_checked(s, checked)
        return view
    return tesseract_client.Table(
        who, get=lambda path: (200, copy.deepcopy(sess)), act=lambda *a, **k: acted.append(a) or {"success": True},
        private=private, secret=lambda sid: contextlib.nullcontext({}), sealed=lambda sid: contextlib.nullcontext({}),
        now=lambda: game.now, sleep=lambda s: None)


def test_tesseracts_client_shows_the_checked_board_not_the_served_one(tess):
    honest = _table(tess, tess.served(), "b", []).view(SID)
    sess = tess.served()
    sess["state"]["data"]["board"]["pull"]["XY>X"]["up"][0] += 500
    sess["state"]["data"]["board"]["mix"][0] += 7
    shown = _table(tess, sess, "b", []).view(SID)
    assert shown["channels"] == honest["channels"] and shown["mix"] == honest["mix"] and shown["you"] == honest["you"]
    stop = tess.served()
    stop["state"]["data"]["board"]["done"][0]["pulses"][0][0] += 1
    seen = _table(tess, stop, "b", []).view(SID)
    assert seen["you"]["unsafe_draw"] and seen["mix_history"] == honest["mix_history"]
    acted: list = []
    out = _table(tess, stop, "b", acted).push(SID, {"XY>X": 1})
    assert out["success"] is False and out["error"].startswith("STOP, do not play this game: ") and acted == []


def test_tesseracts_client_seals_on_an_honest_board_and_not_on_a_round_it_could_not_check(tess):
    acted: list = []
    assert _table(tess, tess.served(), "b", acted).push(SID, {"XY>X": 1})["success"] and acted[0][1] == "seal"
    stored, tess.state = tess.state, tess.unread
    sess = tess.served(read={tess.r1: _sig(tess.r1)})
    tess.state = stored
    acted = []
    out = _table(tess, sess, "b", acted, fetch=_only(D)).push(SID, {"XY>X": 1})
    assert out["success"] is False and acted == []
    assert f"drand round {tess.r1}" in out["error"] and "could not be checked against the beacon yet" in out["error"]


# ── dealt Blotto: the field weights ──────────────────────────────────────────────────────────────────────────


def _dealt(stored: bool = True, **over) -> dict:
    mod = BL.BlottoModule()
    config = {"dealt": True, "weights_round": W, "rand": {"scope": SID}}
    drawn = mod.with_beacon(mod.initial_state(PLAYERS2, config), W, _sig(W))
    state = drawn if stored else mod.initial_state(PLAYERS2, config)       # a read stores nothing: weights shown, no signature
    data = json.loads(json.dumps({**state.data, **mod.derived(drawn.data), **over}))
    return {"session_id": SID, "module_type": mod.MODULE_TYPE, "participants": PLAYERS2, "status": "active",
            "config": config, "state": {"data": data, "metadata": {}}}


def test_dealt_weights_the_beacon_gives_are_committed_on_stored_or_not():
    for stored in (True, False):
        sess = _dealt(stored)
        assert sess["state"]["data"]["weights"] == TRUE_WEIGHTS
        assert rand_client.served_draw_problem(sess, fetch=_fetch) == ""
        assert sess["state"]["data"]["weights"] == TRUE_WEIGHTS
    plain = {"session_id": SID, "module_type": BL.BlottoModule.MODULE_TYPE, "participants": PLAYERS2,
             "state": {"data": BL.BlottoModule().initial_state(PLAYERS2, {}).data}}
    assert rand_client.served_draw_problem(plain, fetch=lambda *a: pytest.fail("nothing is read")) == ""


def test_changed_dealt_weights_are_refused_before_the_commit():
    """F3 (5): the relay serves one player other weights; nothing in the stored record shows it."""
    false = [5 if w != 5 else 1 for w in TRUE_WEIGHTS]
    sess = _dealt(weights=false)
    why = rand_client.served_draw_problem(sess, fetch=_fetch)
    assert why.startswith("STOP, do not play this game: this relay shows the field weights ")
    assert str(false) in why and str(TRUE_WEIGHTS) in why and f"drand round {W}" in why
    assert sess["state"]["data"]["weights"] == TRUE_WEIGHTS, "what the tool goes on to read is the beacon's"


def test_a_false_weights_signature_a_false_scope_and_unreadable_weights_are_refused():
    sess = _dealt()
    sess["state"]["data"]["rand"]["beacon_sig"] = _sig(W + 1)
    assert "is not the beacon's" in rand_client.served_draw_problem(sess, fetch=_fetch)
    sess = _dealt()
    sess["state"]["data"]["rand"]["scope"] = "another_game"
    assert rand_client.SCOPE_PROBLEM in rand_client.served_draw_problem(sess, fetch=_fetch)
    sess = _dealt(stored=False)       # weights shown, and this client can read no round to check them
    why = rand_client.served_draw_problem(sess, fetch=lambda rnd, base=None: None)
    assert "could not be checked against the beacon yet" in why and "STOP" not in why
    assert sess["state"]["data"]["weights"] is None, "weights that were not checked are not shown"


def test_both_commit_tools_check_dealt_weights_and_both_private_views_lay_the_checked_values():
    from pathlib import Path

    import emporia
    src = Path(emporia.__file__).parent
    moves, sdk = (src / "mcp_tools" / "moves.py").read_text("utf-8"), (src / "agent_sdk.py").read_text("utf-8")
    assert "rand_client.served_draw_problem(sess, ms._base())" in moves
    assert "rand_client.served_draw_problem, sess, self.relay_url, self._rand_fetch" in sdk
    for text in ((src / "mcp_tools" / "sessions.py").read_text("utf-8"), sdk):
        assert "checked=checked" in text and "rand_client.lay_checked(sess, checked)" in text


# ── F5: the scope every draw is bound to, and the seat ───────────────────────────────────────────────────────


def _bargain(scope: str = SID, seat_shown: int = 1) -> tuple[dict, dict, float]:
    commits = {"a": _commit(D, 0), "me": {**_commit(D - 1, seat_shown), "hash": "h-me"}}
    sess = {"session_id": SID, "module_type": "emporia:bargain:v2",
            "config": {"rand": {"scope": scope, "commits": commits}}, "state": {"data": {}}}
    rec = {"s": "11" * 32, "nonce": "22" * 32, "seat": 1, "hash": "h-me", "seen_all_at": rand.round_time(D) - 100}
    return sess, rec, rand.round_time(D) + 1


def test_a_served_scope_that_is_not_the_session_id_is_a_stop():
    """F5: the relay serves the game with another scope; the hand computed from it is not the one the game scores,
    and the stored record keeps the right scope, so `verify` passes."""
    sess, rec, now = _bargain()
    honest = rand_client.private_view(sess, "me", dict(rec), now=now, fetch=_fetch)
    assert "values" in honest and not FLAGS & set(honest)
    sess, rec, now = _bargain(scope="another_game")
    view = rand_client.private_view(sess, "me", rec, now=now, fetch=_fetch)
    assert view["unsafe_draw"] == rand_client.SCOPE_PROBLEM and "values" not in view
    sess, rec, now = _bargain()
    sess["state"]["data"] = {"rand": {"scope": "another_game", "commits": sess["config"]["rand"]["commits"]}}
    assert rand_client.private_view(sess, "me", rec, now=now, fetch=_fetch)["unsafe_draw"] == rand_client.SCOPE_PROBLEM


def test_a_served_seat_that_is_not_the_signed_one_is_a_stop():
    """F5: the seat is part of every private draw. A record that holds a signed set was made with the join the relay
    took, so its seat is the one this machine signed."""
    signed = {"seen": rand.seen_hash([_commit(D, 0)], 1)}
    sess, rec, now = _bargain(seat_shown=0)
    sess["config"]["rand"]["commits"]["a"]["seat"] = 1
    view = rand_client.private_view(sess, "me", {**rec, **signed}, now=now, fetch=_fetch)
    assert view["unsafe_draw"] == ("this relay lists you in seat 0, and this machine signed seat 1, so a hand computed "
                                   "here would not be yours") and "values" not in view
    # a record with no signed set (an older join, or a signer with no such kind) takes the relay's seat, as before
    from emporia.modules import bargain as BG
    view = rand_client.private_view(sess, "me", dict(rec), now=now, fetch=_fetch)
    hand, walk = BG.draw(SID, 0, bytes.fromhex(_sig(D)), bytes.fromhex(rec["s"]))
    assert view["values"] == BG._as_dict(hand) and view["walk_away"] == walk


def test_the_seat_of_a_signed_record_is_the_one_a_hand_is_drawn_for():
    from emporia.modules import bargain as BG
    sess, rec, now = _bargain()
    signed = {**rec, "seen": "set", "kept": False}
    view = rand_client.private_view(sess, "me", signed, now=now, fetch=_fetch)
    hand, walk = BG.draw(SID, 1, bytes.fromhex(_sig(D)), bytes.fromhex(rec["s"]))
    assert view["values"] == BG._as_dict(hand) and view["walk_away"] == walk and not FLAGS & set(view)


def test_lay_checked_changes_the_session_in_place_and_nothing_when_there_is_nothing():
    sess = {"state": {"data": {"gate": 1, "open": [2], "moves": []}}}
    rand_client.lay_checked(sess, {"gate": 3, "open": [1, 2]})
    assert sess["state"]["data"] == {"gate": 3, "open": [1, 2], "moves": []}
    rand_client.lay_checked(sess, {})
    rand_client.lay_checked({}, {"gate": 3})
    assert sess["state"]["data"]["gate"] == 3
