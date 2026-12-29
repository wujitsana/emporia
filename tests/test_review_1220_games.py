"""Findings of the 2026-12-20 reviews of 2.1.3, games and money: one test (or a few) per finding.

Integrity H1: a relay-served clock field (`turn_started_at`), limit or count must never make a client send its kept
secret. A Spillway v2 timeout is shown to a client only by what the players signed (the round the last signed drop named,
the move limit in the settings this client signed) on this machine's own beacon clock; Bargain's "decline of the last
offer" reads the signed count; and once a secret has been put into a reveal, the seat sends no other act of the game.

Every test plays under the real round rules (the `beacon_chain` fixture, tests/beacon_chain.py): true signatures, and one
clock that stands still until a test moves it, so the timing tests are exact."""

from __future__ import annotations

import contextlib
import hashlib
import time
from datetime import UTC, datetime, timedelta

import pytest

from emporia import game_settings, rand, rand_client, rand_game, rand_moves, signed_end, turn_witness
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState, load_bundled_modules
from emporia.modules import bargain as BG
from emporia.modules import spillway_v2 as V
from tests import beacon_chain as chains

load_bundled_modules()
NONCE = bytes([9]) * 32
SECRETS = {"a": bytes([1]) * 32, "b": bytes([2]) * 32}
FIRST_BACK = 50                     # the table's own round is this many rounds back: long published
AHEAD_BY = 8                        # a round a move may name now is this many rounds ahead

# every test plays on the test beacon: the real round rules, true signatures, one clock the test moves
pytestmark = pytest.mark.usefixtures("beacon_chain")


def _now() -> int:
    """The round now by the chain's clock (it stands still until a test moves it with `advance` / `to_round`)."""
    return chains.active().round()


def _first() -> int:
    return _now() - FIRST_BACK


def _ahead() -> int:
    return _now() + AHEAD_BY


LIMIT = 600
SIGNED = {"move_time_limit_s": LIMIT}
KEY = game_settings.SIGNED_SETTINGS_KEY


def _sig(round_no: int) -> str:
    """The chain's true signature of a round, as hex."""
    return chains.active().sig(round_no)


def _gate_of(state: SessionState) -> tuple[str, int | None, list[int]]:
    data = state.data
    view = V._view(data)
    who = view["to_move"]
    sig = rand_game.stored_sig(data, view["gate_round"])
    gate = (V.private_gate("sess_x", data["seats"].index(who), view["n"], sig, SECRETS[who], view["free"])
            if view["needs_gate"] else None)
    return who, gate, view["free"]


def _midway() -> tuple[V.SpillwayModuleV2, SessionState]:
    """Three drops in, the play still on (a table round whose opening is won that early is passed over)."""
    for shift in range(60):
        module = V.SpillwayModuleV2()
        first = _first() + shift
        commits = {p: {"hash": rand.commit_hash(s, NONCE), "beacon_round": first, "seat": i}
                   for i, (p, s) in enumerate(SECRETS.items())}
        state = module.initial_state(list(SECRETS), {"rand": {"scope": "sess_x", "commits": commits}})
        state = module.with_beacon(state, first, _sig(first))
        rnd = _ahead() + shift
        for _ in range(3):
            if state.data.get("ended"):
                break
            who, gate, free = _gate_of(state)
            rnd += 1
            pl = {"channel": [c for c in free if c != gate][0], "round": rnd, "gate": gate}
            state = module.with_beacon(module.apply_action(state, SessionAction(
                agent_id=who, action_type="drop", payload=pl)).new_state, rnd, _sig(rnd))
        if not state.data.get("ended"):
            return module, state
    raise AssertionError("no round in sixty gives a board that is still open after three moves")


def _served_as_timed_out(state: SessionState, started: str | None = None) -> dict:
    """The table's data as a relay serves it with the turn's start long ago: by the served clock the move ran out."""
    old = started or (datetime.now(UTC) - timedelta(seconds=LIMIT + 60)).isoformat()
    return {**state.data, "turn_started_at": old}


def _read(data: dict, round_no: int) -> dict:
    """`data` as a client's end check is handed it once this machine has read and checked `round_no`."""
    r = data.get("rand") or {}
    return {**data, "rand": {**r, "beacons": {**(r.get("beacons") or {}), str(round_no): _sig(round_no)}}}


def _entries(state: SessionState, last_round: int | None = None, seen: int | None = None) -> list[dict]:
    """The signed drops of the log. `last_round`: the round the last one names (as signed), in place of the played one;
    `seen`: the round this machine first saw that last drop at (default: when the round it names was published)."""
    out = [{"action": "drop", "sender": m["by"], "payload": {"channel": m["channel"], "round": m["round"], "gate": m["gate"]}}
           for m in state.data["moves"]]
    if last_round is not None:
        out[-1]["payload"]["round"] = last_round
        out[-1][signed_end.SEEN_KEY] = last_round if seen is None else seen
    return out


# ── integrity H1: Spillway v2 ───────────────────────────────────────────────────────────────────────────────────────

def test_h1_a_served_turn_start_does_not_show_a_spillway_timeout():
    """The review's scenario: after a signed drop the relay serves `turn_started_at` in 2020. The last signed drop named a
    round that is not even published, so the move clock cannot have run out: the secret stays."""
    module, state = _midway()
    data = _served_as_timed_out(state, "2020-01-01T00:00:00+00:00")
    assert V.timed_out(data), "the served data alone reads as a move not made in time"
    why = module.signed_end_problem({**data, KEY: SIGNED}, _entries(state), data["seats"])
    assert why and "has not run out" in why


def test_h1_a_served_limit_does_not_shorten_the_signed_one():
    module, state = _midway()
    data = {**_served_as_timed_out(state), "move_time_limit_s": 30}
    # the last signed drop named a round 100 s ago: past a served 30 s, well inside the signed 600 s
    recent = _now() - 33
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, recent), data["seats"]) != ""
    assert V.signed_timeout_problem({"move_time_limit_s": 30}, recent, recent) == "", "(the same round under a signed 30 s is late)"


def test_h1_no_signed_settings_no_timeout_reveal():
    """A machine that holds no settings it signed for the table has no limit to count from: it never reveals on a clock."""
    module, state = _midway()
    data = _served_as_timed_out(state)
    long_ago = _now() - 5000
    assert module.signed_end_problem({**data, KEY: None}, _entries(state, long_ago), data["seats"]) != ""
    assert module.signed_end_problem(data, _entries(state, long_ago), data["seats"]) != ""
    for bad in (None, {}, {"move_time_limit_s": 5}, {"move_time_limit_s": True}, {"move_time_limit_s": "600"}):
        want_ok = bad == {}        # no limit in the signed settings: the game's default applies
        assert (V.signed_timeout_problem(bad, long_ago, long_ago) == "") is want_ok, bad
    for bad_round in (None, 0, -4, True, "9", 1.5):
        assert V.signed_timeout_problem(SIGNED, bad_round, long_ago) != ""


def test_h1_a_timeout_shown_by_signed_data_and_this_machines_clock_releases_the_reveal():
    """The honest case still works: the signed limit has passed since the round the last signed drop named, on this
    machine's clock (a margin of rounds past it). The served state does not keep the secret back: a relay that serves
    the turn as just started, or has not stored the round the last drop named, has no say; only a hold it states
    (the table's wait mark) moves the deadline, and only later."""
    module, state = _midway()
    k = -(-LIMIT // rand.PERIOD_S)
    margin = V.clock_rounds.CLIENT_MARGIN_ROUNDS
    late = _now() - k - margin - 1
    served = _served_as_timed_out(state)
    data = _read(served, late)
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, late), data["seats"]) == ""
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, _now() - k + 3), data["seats"]) != "", \
        "three rounds short of the limit"
    inside = _now() - k - margin + 1
    assert "has not run out" in module.signed_end_problem({**_read(served, inside), KEY: SIGNED}, _entries(state, inside),
                                                          data["seats"]), "inside the margin a relay may still differ"
    # a table served as still on the clock, or with moves the module cannot read, does not keep the secret back
    on = {**data, "turn_started_at": datetime.now(UTC).isoformat()}
    assert module.signed_end_problem({**on, KEY: SIGNED}, _entries(state, late), on["seats"]) == ""
    broken = {**data, "moves": [{"by": "a"}]}
    assert module.signed_end_problem({**broken, KEY: SIGNED}, _entries(state, late), data["seats"]) == ""
    # the round the last drop named is one this machine read and checked: with the beacon late the seat to move could not move
    assert "has not read drand round" in module.signed_end_problem({**served, KEY: SIGNED}, _entries(state, late), data["seats"])
    # a hold the relay states for the round the last drop named: the limit counts from the first round after it
    held = {**data, rand_game._WAIT_KEY: {str(late): rand.round_time(_now())}}
    assert "has not run out" in module.signed_end_problem({**held, KEY: SIGNED}, _entries(state, late), data["seats"])
    long_held = {**data, rand_game._WAIT_KEY: {str(late): rand.round_time(late) + rand_game.BEACON_GIVE_UP_S + 60}}
    assert module.signed_end_problem({**long_held, KEY: SIGNED}, _entries(state, late), data["seats"]) == "", \
        "a hold past the give-up time is no hold"
    # a drop this seat signed itself needs no first sight of it (a seat that reads nothing after its own drop has none)
    unseen = _entries(state, late)
    del unseen[-1][signed_end.SEEN_KEY]
    assert "has not run out" in module.signed_end_problem({**data, KEY: SIGNED}, unseen, data["seats"])
    unseen[-1][signed_end.OWN_KEY] = True
    assert module.signed_end_problem({**data, KEY: SIGNED}, unseen, data["seats"]) == ""
    assert V.signed_timeout_problem(SIGNED, late, late, held_round=_now()) != ""
    assert V.signed_timeout_problem(SIGNED, late, late, held_round="soon") == ""


def test_h1_a_play_ended_by_signed_drops_needs_no_clock():
    """A real end is shown by the drops alone, with or without signed settings (as before)."""
    import random
    rng = random.Random(11)
    module = V.SpillwayModuleV2()
    commits = {p: {"hash": rand.commit_hash(s, NONCE), "beacon_round": _first(), "seat": i}
               for i, (p, s) in enumerate(SECRETS.items())}
    state = module.with_beacon(module.initial_state(list(SECRETS), {"rand": {"scope": "sess_x", "commits": commits}}),
                               _first(), _sig(_first()))
    rnd = _ahead()
    while not state.data.get("ended"):
        who, gate, free = _gate_of(state)
        rnd += 1
        pl = {"channel": rng.choice([c for c in free if c != gate]), "round": rnd, "gate": gate}
        state = module.with_beacon(module.apply_action(state, SessionAction(
            agent_id=who, action_type="drop", payload=pl)).new_state, rnd, _sig(rnd))
    assert module.signed_end_problem(state.data, _entries(state), state.data["seats"]) == ""
    assert module.signed_end_problem(state.data, _entries(state)[:-1], state.data["seats"]) != ""


def test_h1_a_drop_that_names_an_old_round_gives_the_seat_its_whole_limit_from_when_it_saw_it():
    """A relay working with the other seat takes its drop naming a round long past: by that round alone the answering
    seat's clock would have run out the moment it first saw the drop. The limit counts from this machine's first sight."""
    module, state = _midway()
    data = _served_as_timed_out(state)
    k = -(-LIMIT // rand.PERIOD_S)
    old = _now() - 5000
    just_now = _entries(state, old, seen=_now())
    assert "has not run out" in module.signed_end_problem({**data, KEY: SIGNED}, just_now, data["seats"])
    never = _entries(state, old)
    del never[-1][signed_end.SEEN_KEY]                      # no first sight on this machine: counted as seen now
    assert "has not run out" in module.signed_end_problem({**data, KEY: SIGNED}, never, data["seats"])
    for odd in (True, "5", 0, -3, 2.5):                     # a sight that is no round is no sight
        assert V.signed_timeout_problem(SIGNED, old, odd) != ""
    short = _entries(state, old, seen=_now() - k + 3)
    assert module.signed_end_problem({**data, KEY: SIGNED}, short, data["seats"]) != "", "three rounds short of the limit"
    seen_long_ago = _entries(state, old, seen=_now() - k - 3)
    assert module.signed_end_problem({**_read(data, old), KEY: SIGNED}, seen_long_ago, data["seats"]) == "", \
        "the whole signed limit has passed since this machine saw the drop: the reveal goes"


def test_h1_first_sight_is_this_machines_own_note_of_a_head_at_or_after_the_entry():
    log = [{"genesis": True, "block_hash": "g" * 64}, {"action": "drop", "block_hash": "1" * 64},
           {"action": "drop", "block_hash": "2" * 64}, {"action": "drop", "block_hash": "3" * 64}]
    rec = {"head_seen": {"2" * 64: 900, "3" * 64: 950, "f" * 64: 5, "1" * 64: "soon"}}
    got = signed_end.seen_entries([dict(e) for e in log[1:]], log, rec)
    assert [e.get(signed_end.SEEN_KEY) for e in got] == [900, 900, 950], \
        "the first drop was visible in the head noted at 900; a head not in this log, or no round, says nothing"
    assert signed_end.seen_entries(log[1:], log, {}) == log[1:] and signed_end.seen_entries(log[1:], None, rec) == log[1:]
    assert signed_end.SEEN_KEY not in signed_end.seen_entries(log[3:], log, {"head_seen": {"2" * 64: 900}})[0], \
        "a head from before the entry is no sight of it"


# ── integrity H1: the settings a client signed are what a hook reads ────────────────────────────────────────────────

class _Store:
    def __init__(self, rec: dict | None = None):
        self.rec = dict(rec or {})

    def __call__(self):
        return contextlib.nullcontext(self.rec)


def test_h1_the_client_keeps_the_hash_of_the_settings_it_signed():
    config = {"move_time_limit_s": 900, "drops": 8, "rand": {"commits": {"x": 1}}, "chat": True}
    claim = game_settings.claim_of(config, ["commit", "witness"])
    store = _Store({"s": "aa" * 32, "nonce": "bb" * 32})
    turn_witness.note_claim(store, claim, "emporia:spillway:v2")
    assert store.rec[game_settings.KEPT_KEY] == game_settings.settings_sha256(config) and turn_witness.owes(store)
    assert game_settings.kept_settings(store.rec, config) == {"move_time_limit_s": 900, "drops": 8}
    # what the relay writes into the config (the commitments, chat) is not a setting; a changed limit is
    assert game_settings.kept_settings(store.rec, {**config, "rand": {"commits": {"x": 1, "y": 2}}}) is not None
    assert game_settings.kept_settings(store.rec, {**config, "move_time_limit_s": 30}) is None
    assert game_settings.kept_settings({}, config) is None and game_settings.kept_settings(store.rec, None) is None
    turn_witness.note_claim(store, claim, "emporia:spillway:v2", False)             # the join was not taken
    assert game_settings.KEPT_KEY not in store.rec and not turn_witness.owes(store)
    plain = _Store()                                         # a game with no kept secret gets no record written for it
    turn_witness.note_claim(plain, game_settings.claim_of(config, ["creation"]), "emporia:spillway:v2")
    assert plain.rec == {}


def test_h1_the_end_check_hands_a_hook_the_signed_settings_and_never_served_ones():
    seen: list[dict] = []

    class _Game:
        def signed_end_problem(self, data, entries, seats):
            seen.append(data)
            return ""

    config = {"move_time_limit_s": 900}
    sess = {"session_id": "sess_h1", "config": config,
            "state": {"data": {KEY: {"move_time_limit_s": 30}, "move_time_limit_s": 30}}}
    real = signed_end.signed_moves
    signed_end.signed_moves = lambda *a, **k: ([], ["a", "b"], "")
    try:
        rec = {game_settings.KEPT_KEY: game_settings.settings_sha256(config)}
        assert signed_end.end_problem(_Game, sess, rec, "a", [], {}) == ""
        assert seen[-1][KEY] == {"move_time_limit_s": 900}, "the signed settings, not the ones the relay put in the data"
        assert signed_end.end_problem(_Game, sess, {}, "a", [], {}) == ""
        assert seen[-1][KEY] is None, "no record of signed settings: none, whatever the served data carries"
        other = {**sess, "config": {"move_time_limit_s": 30}}
        assert signed_end.end_problem(_Game, other, rec, "a", [], {}) == ""
        assert seen[-1][KEY] is None, "a served config that is not the signed one gives no settings"
    finally:
        signed_end.signed_moves = real


# ── integrity H1: no act after the secret has left ───────────────────────────────────────────────────────────────────

def _served(game: str, data: dict | None = None) -> dict:
    return {"session_id": "sess_h1", "module_type": game, "status": "active", "participants": ["x", "me"],
            "step_number": 2, "state": {"data": data or {}}}


def test_h1_after_the_secret_left_no_further_drop_is_sent():
    game = MODULE_REGISTRY["emporia:spillway:v2"]
    kept = _Store({"s": "aa" * 32, "nonce": "bb" * 32, "seat": 1, "hash": "h"})
    data = {"rand": {"round": 5}, "moves": []}
    now = chains.active().wall()
    before = rand_moves.move_plan(_served(game.MODULE_TYPE, data), "drop", {"channel": 3}, now, kept, cls=game,
                                  check=lambda: "")
    assert isinstance(before, rand_moves.Move), "before any reveal a drop goes"
    refused = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, now, kept, cls=game,
                                   check=lambda: "", ended=lambda rec: "the end is not signed")
    assert isinstance(refused, rand_moves.Refusal) and rand_client.SECRET_SENT not in kept.rec, "nothing left: nothing noted"
    sent = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, now, kept, cls=game,
                                check=lambda: "", ended=lambda rec: "")
    assert sent == rand_moves.Move({"s": "aa" * 32, "nonce": "bb" * 32}) and kept.rec[rand_client.SECRET_SENT] is True
    after = rand_moves.move_plan(_served(game.MODULE_TYPE, data), "drop", {"channel": 3}, now, kept, cls=game,
                                 check=lambda: "")
    assert isinstance(after, rand_moves.Refusal) and "already sent your secret" in after.why
    again = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, now, kept, cls=game,
                                 check=lambda: "", ended=lambda rec: "")
    assert isinstance(again, rand_moves.Move), "the reveal itself may be sent again (a retry)"
    assert rand_client.after_secret_problem(kept.rec, "void") == "" and rand_client.after_secret_problem({}, "drop") == ""


# ── integrity H1: Bargain's last offer ───────────────────────────────────────────────────────────────────────────────

def _entry(sender: str, action: str, **payload) -> dict:
    return {"sender": sender, "action": action, "payload": payload}


def test_h1_bargain_reads_the_last_offer_from_the_signed_count():
    """A relay that serves `max_offers: 2` at a table signed for 6 must not make a decline of the second offer an end."""
    bargain = BG.BargainModule()
    offer = _entry("a", "offer", keep={"silk": 2, "spice": 1, "amber": 0})
    two = [offer, offer, _entry("b", "decline")]
    served = {"max_offers": 2}
    assert bargain.signed_end_problem({**served, KEY: {"max_offers": 6}}, two, ["a", "b"]) != ""
    assert bargain.signed_end_problem({**served, KEY: {}}, two, ["a", "b"]) != "", "signed with the default of 6"
    assert bargain.signed_end_problem({**served, KEY: {"max_offers": 2}}, two, ["a", "b"]) == ""
    six = [offer] * 6 + [_entry("b", "decline")]
    assert bargain.signed_end_problem({**served, KEY: {}}, six, ["a", "b"]) == ""
    assert bargain.signed_end_problem({**served, KEY: {"max_offers": 6}}, [offer, _entry("b", "accept")], ["a", "b"]) == ""
    # no signed settings on this machine (a 2.1.2 relay takes none): the served count, as 2.1.2 read it, if a table can have it
    assert bargain.signed_end_problem(served, two, ["a", "b"]) == ""
    assert bargain.signed_end_problem({"max_offers": 0}, [offer, _entry("b", "decline")], ["a", "b"]) != ""
    assert bargain.signed_end_problem({"max_offers": "1"}, [offer, _entry("b", "decline")], ["a", "b"]) != ""


# ── integrity M2: inside the signer, no stored threshold applies on a network that is not a testnet ──────────────────

def test_m2_the_signer_holds_every_payment_that_is_not_on_a_testnet_whatever_threshold_it_stores():
    """Policy: mainnet unlocked, threshold 500 (what setup suggests and `signer add` copies). A 4.99 USDC payment on Base
    was signed with no question; it now waits for the person. A testnet payment keeps the stored threshold."""
    from pathlib import Path

    import pytest

    from emporia import agent_wallet
    asked: list[str] = []
    env = {"EMPORIA_X402_MAINNET": "1", "EMPORIA_PAYMENT_APPROVAL_CENTS": "500",
           "EMPORIA_X402_PAY_NETWORKS": "eip155:84532,eip155:8453"}
    scope = agent_wallet.Scope(env=env, key_dir=Path("."), approver=lambda m: asked.append(m) or True)
    with agent_wallet.scope(scope):
        agent_wallet.require_approval("a", 4_990_000, "USDC on Base Sepolia", {"rail": "x402", "network": "eip155:84532"})
        assert asked == [], "a testnet payment under the stored threshold is not asked"
        agent_wallet.require_approval("a", 5_010_000, "USDC on Base Sepolia", {"rail": "x402", "network": "eip155:84532"})
        assert len(asked) == 1, "a testnet payment above it is"
        agent_wallet.require_approval("a", 4_990_000, "USDC on Base", {"rail": "x402", "network": "eip155:8453"})
        assert len(asked) == 2 and "every payment needs your approval" in asked[-1]
        agent_wallet.require_approval("a", 1, "in stablecoin on Tempo", {"rail": "tempo", "network": "eip155:4217"})
        assert len(asked) == 3, "the smallest mainnet payment waits too"
        for terms in (None, {}, {"network": ""}, {"network": "eip155:999999"}, {"network": None}):
            before = len(asked)
            agent_wallet.require_approval("a", 1, "to somewhere", terms)
            assert len(asked) == before + 1, f"a network that is not a known testnet is real money: {terms}"
    # with no way to ask, a mainnet payment in the signer is refused, not signed
    with agent_wallet.scope(agent_wallet.Scope(env=env, key_dir=Path("."), approver=None)):
        with pytest.raises(agent_wallet.AgentWalletError, match="Not paid"):
            agent_wallet.require_approval("a", 1, "USDC on Base", {"rail": "x402", "network": "eip155:8453"})
    # a policy with no threshold at all: the same
    bare = agent_wallet.Scope(env={"EMPORIA_X402_MAINNET": "1"}, key_dir=Path("."), approver=lambda m: asked.append(m) or True)
    with agent_wallet.scope(bare):
        before = len(asked)
        agent_wallet.require_approval("a", 1, "USDC on Base", {"rail": "x402", "network": "eip155:8453"})
        agent_wallet.require_approval("a", 9_000_000, "USDC on Base Sepolia", {"rail": "x402", "network": "eip155:84532"})
        assert len(asked) == before + 1


# ── agent-games G1: the waiting seat hears of a timeout from the sweep, so no reveal window is shorter than that ──────

def test_g1_a_short_reveal_window_cannot_close_before_the_sweep_tells_the_waiting_seat():
    """The review's table: `move_time_limit_s: 30, reveal_window_s: 30`. The seat that let its own clock run out reveals
    at once; the other hears of it from the sweep, up to 300 s later. It still has its window then."""
    module = V.SpillwayModuleV2()
    asked = {"move_time_limit_s": 30, "reveal_window_s": 30}
    assert module.validate_config(asked)[0] is True
    assert module.initial_state(["a", "b"], asked).data["reveal_window_s"] == V.REVEAL_FLOOR_S >= 300 + 120
    assert module.initial_state(["a", "b"], {}).data["reveal_window_s"] == 600, "the default is as it was"
    assert module.initial_state(["a", "b"], {"move_time_limit_s": 3000}).data["reveal_window_s"] == 3000
    _, state = _midway()
    data = {**state.data, "move_time_limit_s": 30, "reveal_window_s": V.REVEAL_FLOOR_S}
    late = V._view(data)["to_move"]
    other = next(p for p in data["seats"] if p != late)

    def at(seconds_past_the_limit: float) -> SessionState:
        started = datetime.now(UTC) - timedelta(seconds=30 + seconds_past_the_limit)
        return SessionState(data={**data, "turn_started_at": started.isoformat()}, current_agent=late,
                            step_number=state.step_number, metadata={"participants": list(data["seats"])})
    reveal = SessionAction(agent_id=late, action_type="reveal", payload={"s": SECRETS[late].hex(), "nonce": NONCE.hex()})
    told = module.apply_action(at(1), reveal).new_state            # the late mover reveals a second after its own timeout
    waiting = SessionState(data={**told.data, "turn_started_at": at(300).data["turn_started_at"]}, current_agent=late,
                           step_number=told.step_number, metadata=told.metadata)
    assert module.is_terminal(waiting) == (False, {}), "a full sweep later the seat that waited has not forfeited"
    theirs = SessionAction(agent_id=other, action_type="reveal", payload={"s": SECRETS[other].hex(), "nonce": NONCE.hex()})
    assert module.validate_action(waiting, theirs)[0] is True
    over, out = module.is_terminal(module.apply_action(waiting, theirs).new_state)
    assert over and out["termination"] == "timeout" and out["winner"] == other, "the seat that missed its move loses"


# ── agent-games G2, G3, G5: Liar's dice with a seat that left ────────────────────────────────────────────────────────

DICE_SIG = hashlib.sha256(b"a round's signature").hexdigest()
FOUR = list("abcd")


def _dice_secrets(refusers: str = "") -> dict:
    return {p: {"s": (bytes([i + 1]) * 32).hex(), "nonce": "00" * 32} for i, p in enumerate(FOUR) if p not in refusers}


def _dice_running(started: datetime, bids: list[dict], left: dict | None = None) -> SessionState:
    from emporia.modules import liars_dice as LD
    assert LD.LiarsDiceModule.PLAYS_ON_WITHOUT_A_SEAT
    data = {"rand": {"scope": "s", "beacon_sig": DICE_SIG, "round": 7}, "seats": FOUR, "players": 4, "dice": 2,
            "ones_wild": False, "move_time_limit_s": 600, "bids": bids, "turn_started_at": started.isoformat()}
    return SessionState(data=data, current_agent="a", step_number=len(bids),
                        metadata={"participants": FOUR, **({"left": left} if left else {})})


def test_g2_the_seat_after_a_leaver_gets_a_full_move_not_the_leavers_spent_clock():
    """Four seats, limit 600 s. The seat to bid waits 599 s and leaves: the next seat is on the clock from the leave."""
    from emporia.game_kit import leavers
    from emporia.modules import liars_dice as LD
    module = LD.LiarsDiceModule()
    now = datetime.now(UTC)
    order = module._order(_dice_running(now, []).data, FOUR)
    first, second = order[0], order[1]
    spent = now - timedelta(seconds=602)                       # the turn began 602 s ago: the leaver's clock is spent
    mark = leavers.stamped({"step": 0}, (now - timedelta(seconds=3)).timestamp(), turn_passed=True)
    assert leavers.rule_mark(mark) == {"step": 0}, "the stamp is the relay's clock fact, no rule's: a verifier does not compare it"
    state = _dice_running(spent, [], {first: mark})
    assert module.is_terminal(state) == (False, {}), "three seconds after the leave nobody has timed out"
    bid = SessionAction(agent_id=second, action_type="bid", payload={"quantity": 1, "face": 3})
    assert module.validate_action(state, bid) == (True, ""), "and the seat that inherited the turn may bid"
    # a full limit after the leave the inheriting seat is the one that did not move
    long_ago = leavers.stamped({"step": 0}, (now - timedelta(seconds=601)).timestamp(), turn_passed=True)
    over, out = module.is_terminal(_dice_running(now - timedelta(seconds=1300), [], {first: long_ago}))
    assert over and out["termination"] == "timeout" and second in out["reason"]
    # a leave of a seat that was not to move passes no turn and moves no clock
    idle = leavers.stamped({"step": 0}, now.timestamp())
    assert "turn_passed_at" not in idle
    over, out = module.is_terminal(_dice_running(spent, [], {order[2]: idle}))
    assert over and out["termination"] == "timeout" and first in out["reason"]
    # a stamp older than the turn's own start (a bid landed since) changes nothing; one that cannot be read is ignored
    data = _dice_running(now, []).data
    assert leavers.started_after_leave(data, {"left": {first: long_ago}}, "turn_started_at") is data
    assert leavers.started_after_leave(data, {"left": {first: {"step": 0, "turn_passed_at": "soon"}}}, "turn_started_at") is data
    assert leavers.started_after_leave(data, {"left": {first: {"step": 0, "turn_passed_at": 5}}}, "turn_started_at") is data


def test_g2_the_leave_route_stamps_only_the_seat_that_was_to_move():
    import emporia.relay_server  # noqa: F401  (the routes load with the relay)
    from emporia.modules import liars_dice as LD
    from emporia.routes.sessions import finish
    module = LD.LiarsDiceModule()
    state = _dice_running(datetime.now(UTC), [])
    order = module._order(state.data, FOUR)
    assert finish._was_to_move(module, state, order[0]) is True
    assert finish._was_to_move(module, state, order[1]) is False
    gone = SessionState(data=state.data, current_agent="a", step_number=0,
                        metadata={**state.metadata, "left": {order[0]: {"step": 0}}})
    assert finish._was_to_move(module, gone, order[1]) is True, "with the first seat gone the second is to move"
    assert finish._was_to_move(object(), state, order[0]) is False, "a game that names no seat to move"


def _dice_called(bidder: str, challenger: str, face: int, quantity: int, refusers: str, left: dict, withhold: bool = True):
    from emporia.modules import liars_dice as LD
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    reveals = {p: v for p, v in _dice_secrets(refusers).items() if p not in left}
    data = {"rand": {"scope": "s", "beacon_sig": DICE_SIG, "reveals": reveals}, "seats": FOUR,
            "players": 4, "dice": 2, "ones_wild": False, "reveal_by": past,
            "bids": [{"n": 1, "by": bidder, "quantity": quantity, "face": face}],
            "ended": {"how": "liar", "by": challenger, "bid": 1, "bidder": bidder}}
    over, out = LD.LiarsDiceModule()._settle(data, FOUR, {"withhold_v2": withhold, "left": left})
    assert over
    return out


def _a_face_shown(by: str, others: str) -> int:
    """A face among the dice the revealed seats `by` + `others` hold (so a bid of one of it is already good)."""
    from emporia.modules import liars_dice as LD
    data = {"rand": {"scope": "s", "beacon_sig": DICE_SIG, "reveals": _dice_secrets()}, "dice": 2}
    return LD.LiarsDiceModule()._dice(data, FOUR)[by][0]


def test_g3_a_seat_that_left_is_not_named_the_winner_of_a_forfeit():
    """The review's table (every seat signed `withhold-v2`): B bids and leaves before the call, C calls liar, A and C
    reveal, D refuses, and the dice shown already make the bid good. B was named the winner with +1 and rating 1.0."""
    face = _a_face_shown("a", "c")
    out = _dice_called("b", "c", face, 1, refusers="d", left={"b": {"step": 1}})
    assert out["winner"] is None and out["outcome_type"] == "draw" and out["termination"] == "forfeit"
    assert out["points"].get("b", 0) == 0 and out["rating_scores"].get("b", 0.5) != 1.0
    assert out["points"]["c"] == -1 and out["points"]["d"] == -1, "the penalties stand: the challenge failed, d refused"
    assert out["tied"] == ["a"] and out["refused_by"] == ["d"] and out["no_win"] is True
    # with the bidder still at the table the same play is its win, as before
    stays = _dice_called("b", "c", face, 1, refusers="d", left={})
    assert stays["winner"] == "b" and stays["points"]["b"] == 1 and stays["rating_scores"]["b"] == 1.0


def test_g5_a_leavers_standing_claim_takes_no_point_when_everyone_revealed():
    face = _a_face_shown("a", "c")
    out = _dice_called("b", "c", face, 1, refusers="", left={"b": {"step": 1}})
    assert out["winner"] is None and out["outcome_type"] == "draw" and out["termination"] == "bid_held"
    assert out["points"]["b"] == 0, "nobody takes the point of a seat that left"
    assert out["points"]["c"] == -1 and sorted(out["tied"]) == ["a", "d"]


# ── agent-games G4: Tesseract takes only a whole-number round ────────────────────────────────────────────────────────

def test_g4_a_float_epoch_is_refused_and_a_stored_one_never_breaks_a_leave(monkeypatch):
    from emporia.modules import tesseract as T
    r0 = rand.round_at(datetime(2026, 1, 1, tzinfo=UTC).timestamp())
    now = datetime.fromtimestamp(rand.round_time(r0) + 60, UTC)
    monkeypatch.setattr(T.clock, "now", lambda: now)
    monkeypatch.setattr(rand_game, "now", lambda: now)
    monkeypatch.setattr(T, "_sig", lambda data, rnd: b"\x01")
    seats = ["a", "b", "c"]
    data = {"game": T.GAME_ID_V2, "seats": seats, "move_time_limit_s": 600, "reveal_window_s": 600,
            "phase_started_at": datetime.fromtimestamp(rand.round_time(r0), UTC).isoformat(), "seals": {}, "opens": {},
            "rand": {"round": r0, "scope": "s", "beacon_sig": "00", "beacons": {}, "reveals": {}, "commits": {}}}
    state = SessionState(data=data, current_agent="a", step_number=3, metadata={"participants": seats})
    module = MODULE_REGISTRY[T.GAME_ID_V2]()

    def seal(epoch):
        return module.validate_action(state, SessionAction(agent_id="a", action_type="seal",
                                                           payload={"commitment": "a" * 64, "epoch": epoch}))
    assert seal(1) == (True, "")
    for odd in (1.0, True, "1", None, [1]):
        ok, why = seal(odd)
        assert ok is False and "name epoch 1" in why, odd
    # a table that stored such a key before this check: a leave still gets its mark (it was a 500 for every seat)
    held = {**data, "seals": {"1.0": {"a": {"commitment": "x"}}, "1": {"b": {"commitment": "y"}}},
            "opens": {"1": {"b": {"move": {"push": {}}, "nonce": "n"}}}}
    assert T.leave_epoch(held, "c") == 1 and T.leave_epoch(held, "b") == 2
    assert module.seat_left(SessionState(data=held, current_agent="a", step_number=3,
                                         metadata={"participants": seats}), "c") == {"epoch": 1}


# ── agent-games G6: no drop after a revealed secret ──────────────────────────────────────────────────────────────────

def test_g6_the_relay_takes_no_drop_once_a_secret_is_revealed():
    """A reveal taken on a move timeout stays: if the clock then reads as running again (a hold, a restart's spare), the
    table does not play on with a secret public."""
    module, state = _midway()
    stalled = SessionState(data=_served_as_timed_out(state), current_agent=state.current_agent,
                           step_number=state.step_number, metadata={"participants": list(state.data["seats"])})
    late = V._view(stalled.data)["to_move"]
    other = next(p for p in stalled.data["seats"] if p != late)
    revealed = module.apply_action(stalled, SessionAction(agent_id=other, action_type="reveal", payload={
        "s": SECRETS[other].hex(), "nonce": NONCE.hex()})).new_state
    # the clock is read as running again
    again = SessionState(data={**revealed.data, "turn_started_at": datetime.now(UTC).isoformat()},
                         current_agent=revealed.current_agent, step_number=revealed.step_number, metadata=revealed.metadata)
    assert not V.timed_out(again.data)
    who, gate, free = _gate_of(again)
    assert who == late
    drop = SessionAction(agent_id=late, action_type="drop",
                         payload={"channel": [c for c in free if c != gate][0],
                                  "round": state.data["moves"][-1]["round"] + 4, "gate": gate})
    ok, why = module.validate_action(again, drop)
    assert ok is False and "secret has been revealed" in why
    before = SessionState(data={**state.data, "turn_started_at": datetime.now(UTC).isoformat()},
                          current_agent=state.current_agent, step_number=state.step_number, metadata=again.metadata)
    ok, why = module.validate_action(before, drop)
    assert ok, f"the same drop with no secret revealed is taken ({why})"


# ── integrity L6: `emporia signer policy NAME set` loosens nothing without a person ──────────────────────────────────

def test_l6_only_a_person_loosens_the_signers_policy(tmp_path, monkeypatch, capsys):
    import argparse

    from emporia import signer
    from emporia.cli import signer_add
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "signer"))
    start = {"EMPORIA_X402_PAY_NETWORKS": "eip155:84532", "EMPORIA_X402_MAX_PAYMENT_CENTS": "500",
             "EMPORIA_X402_MAX_DAILY_CENTS": "2000", "EMPORIA_PAYMENT_APPROVAL_CENTS": "300"}
    signer.save_policy("held", start)

    def set_(key: str, value: str) -> int:
        return signer_add._signer_policy(argparse.Namespace(name="held", rest=["set", key, value], lock=False))

    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: False)        # an agent's terminal tool, a script
    loosening = [("EMPORIA_X402_MAX_PAYMENT_CENTS", "99999"), ("EMPORIA_X402_MAX_DAILY_CENTS", "2001"),
                 ("EMPORIA_PAYMENT_APPROVAL_CENTS", "301"), ("EMPORIA_X402_PAY_NETWORKS", "eip155:84532,eip155:42431"),
                 ("EMPORIA_SIGN_LIMITS", "post=100000"), ("EMPORIA_PAYOUT_ADDRESSES", "0x" + "ab" * 20),
                 ("EMPORIA_SIGNER_OPEN_PER_MIN", "100000")]
    for key, value in loosening:
        assert set_(key, value) == 1, key
        assert "only a person" in capsys.readouterr().out, key
    assert signer.policy("held")["env"] == start, "nothing was changed"
    # tightening stays open: a lower cap, asking sooner
    assert set_("EMPORIA_X402_MAX_PAYMENT_CENTS", "100") == 0 and set_("EMPORIA_PAYMENT_APPROVAL_CENTS", "0") == 0
    env = signer.policy("held")["env"]
    assert env["EMPORIA_X402_MAX_PAYMENT_CENTS"] == "100" and env["EMPORIA_PAYMENT_APPROVAL_CENTS"] == "0"
    # a person raises a cap as before
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
    assert set_("EMPORIA_X402_MAX_PAYMENT_CENTS", "900") == 0
    assert signer.policy("held")["env"]["EMPORIA_X402_MAX_PAYMENT_CENTS"] == "900"
    # the rule itself: unreadable values and every non-spend name are a person's
    assert signer_add._policy_loosens("EMPORIA_X402_MAX_DAILY_CENTS", "lots", start) is True
    assert signer_add._policy_loosens("EMPORIA_X402_MAX_DAILY_CENTS", "", start) is True
    assert signer_add._policy_loosens("EMPORIA_PAYMENT_APPROVAL_CENTS", "", start) is True, "clearing it asks never"
    assert signer_add._policy_loosens("EMPORIA_X402_MAX_DAILY_CENTS", "2000", start) is False
    assert signer_add._policy_loosens("EMPORIA_X402_PAY_NETWORKS", "eip155:84532", start) is False


# ── integrity L8: two money records fail closed when they cannot be read ─────────────────────────────────────────────

def test_l8_a_damaged_day_record_stops_unattended_spending_and_is_not_replaced(monkeypatch, tmp_path):
    """`autonomy-day.json` holds what unattended turns spent today. Unparsable, it read as empty: the allowance began
    again, and the next write replaced it."""
    import json

    from emporia import autonomy, autonomy_spend
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv("EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", "500")
    entry = {"origin": "rounds", "sender": "", "at": time.time(), "writes": 0, "new_dms": []}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))
    day = tmp_path / autonomy.DAY_FILE
    assert autonomy.gate_spend(1_000_000) == "" and autonomy.spent_today_atomic() == 1_000_000     # no record yet: made
    for damaged in ("{not json", "", "[]", "7"):
        day.write_text(damaged)
        why = autonomy.gate_spend(1_000_000)
        assert why.startswith("Blocked by Emporia") and "cannot be read" in why, damaged
        autonomy_spend.refund_spend(1_000_000)             # a refund leaves it alone too
        assert day.read_text() == damaged, "the damaged record is still there for a person to look at"
    # opening a new room in an unattended turn writes the same record: it must not replace a damaged one either
    day.write_text("{not json")
    refused = autonomy._count_write(autonomy.current(), "create_room", {})
    assert refused.startswith("Blocked by Emporia") and day.read_text() == "{not json"
    day.unlink()
    assert autonomy.gate_spend(1_000_000) == "", "with the file moved away by its person, spending is counted afresh"


def test_l8_a_damaged_in_flight_record_pays_nothing(monkeypatch, tmp_path):
    """`paid_inflight` notes a payment that was sent and not yet answered. Unreadable, it read as empty: the open
    payment was forgotten and the route could be paid a second time."""
    import json

    import pytest

    from emporia import paid_inflight
    path = tmp_path / "keys" / "me.inflight.json"
    monkeypatch.setattr(paid_inflight, "inflight_path", lambda aid: path)
    key = paid_inflight.route_key("POST", "https://relay.example/rooms/r/join")
    paid_inflight.guard("me", key, "x")                                        # no record yet: nothing is open
    assert paid_inflight.pending("me") == []
    path.parent.mkdir(parents=True, exist_ok=True)
    for damaged in ("{not json", "", "[]", json.dumps({key: "not an entry"})):
        path.write_text(damaged)
        with pytest.raises(paid_inflight.PaymentInFlight, match="cannot be read"):
            paid_inflight.guard("me", key, "x")
        with pytest.raises(paid_inflight.PaymentInFlight, match="cannot be read"):
            paid_inflight.begin("me", key, payee="0x" + "ab" * 20, amount=1000)
        monkeypatch.setattr("emporia.autonomy.unattended_live", lambda: "")       # its person, at the keyboard
        with pytest.raises(paid_inflight.PaymentInFlight):
            paid_inflight.release("me", key)
        assert path.read_text() == damaged, "nothing replaced it"
        assert paid_inflight.pending("me") == [], "a listing reads it as empty and refuses nothing by itself"
    path.write_text(json.dumps({}))
    paid_inflight.guard("me", key, "x")


# ── integrity L1, L5: a record of any shape gets an answer, and a verify does a bounded amount of pairing ────────────

def test_l1_a_record_with_a_state_of_the_wrong_shape_is_a_fail_not_a_traceback():
    from emporia import beacon_game
    module = V.SpillwayModuleV2()
    for state in ([1, 2], 7, "state", {"metadata": [1]}, {"metadata": 5, "data": {}}, {"data": [1]},
                  {"metadata": {"table_acts": 3}, "data": 9}):
        for log in (None, [], [{"genesis": True}]):
            got = beacon_game.check_record(module, {"session_id": "sess_l1", "module_type": V.GAME_ID,
                                                    "participants": ["a", "b"], "state": state}, None, None, log)
            assert got is None or got[0] != beacon_game.OK, (state, got)


def test_l5_a_log_stuffed_with_round_proofs_costs_a_bounded_number_of_checks(monkeypatch):
    from emporia import beacon, beacon_game
    from emporia.game_kit import leavers
    calls: list[int] = []
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: calls.append(rnd) or False)
    lost = 1000
    session = {"session_id": "sess_l5", "outcome": {"beacon_lost": lost}, "state": {"data": {}, "metadata": {}}}

    def proof(rnd: int, sig: str) -> dict:
        return {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF,
                "payload": {"agent_id": "a", "round": rnd, "beacon_signature": sig}}
    module = V.SpillwayModuleV2()
    # the same proof a thousand times is one check
    assert beacon_game.lost_round_disproof(module, session, None, [proof(lost, "aa")] * 1000) == "" and len(calls) == 1
    calls.clear()
    # a thousand different ones: the check stops, and the record is not read as an honest void
    why = beacon_game.lost_round_disproof(module, session, None, [proof(lost + i, f"{i:04x}") for i in range(1000)])
    assert len(calls) == beacon_game.MAX_PROOFS_CHECKED and "more than a relay keeps" in why
    calls.clear()
    # what a relay keeps for one table (16) is read in full, and a true one among them still disproves the void
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: calls.append(rnd) or sig == "true")
    few = [proof(lost + i, f"{i:04x}") for i in range(15)] + [proof(lost, "true")]
    assert "was not out of reach" in beacon_game.lost_round_disproof(module, session, None, few) and len(calls) == 16
    # stored beacons: more than any game draws from are not checked one by one
    assert beacon_game.MAX_STORED_BEACONS >= 64
