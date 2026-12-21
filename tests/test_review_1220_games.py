"""Findings of the 2026-12-20 reviews of 2.1.3, games and money: one test (or a few) per finding.

Integrity H1: a relay-served clock field (`turn_started_at`), limit or count must never make a client send its kept
secret. A Spillway v2 timeout is shown to a client only by what the players signed (the round the last signed drop named,
the move limit in the settings this client signed) on this machine's own beacon clock; Bargain's "decline of the last
offer" reads the signed count; and once a secret has been put into a reveal, the seat sends no other act of the game."""

from __future__ import annotations

import contextlib
import hashlib
import time
from datetime import UTC, datetime, timedelta

from emporia import game_settings, rand, rand_client, rand_game, rand_moves, signed_end, turn_witness
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState, load_bundled_modules
from emporia.modules import bargain as BG
from emporia.modules import spillway_v2 as V

load_bundled_modules()
NONCE = bytes([9]) * 32
SECRETS = {"a": bytes([1]) * 32, "b": bytes([2]) * 32}
NOW_ROUND = rand.round_at(time.time())
FIRST = NOW_ROUND - 50              # the table's own round, long published
AHEAD = NOW_ROUND + 8               # a round a move may name now
LIMIT = 600
SIGNED = {"move_time_limit_s": LIMIT}
KEY = game_settings.SIGNED_SETTINGS_KEY


def _sig(round_no: int) -> bytes:
    return hashlib.sha256(b"sig%d" % round_no).digest()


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
        first = FIRST + shift
        commits = {p: {"hash": rand.commit_hash(s, NONCE), "beacon_round": first, "seat": i}
                   for i, (p, s) in enumerate(SECRETS.items())}
        state = module.initial_state(list(SECRETS), {"rand": {"scope": "sess_x", "commits": commits}})
        state = module.with_beacon(state, first, _sig(first).hex())
        rnd = AHEAD + shift
        for _ in range(3):
            if state.data.get("ended"):
                break
            who, gate, free = _gate_of(state)
            rnd += 1
            pl = {"channel": [c for c in free if c != gate][0], "round": rnd, "gate": gate}
            state = module.with_beacon(module.apply_action(state, SessionAction(
                agent_id=who, action_type="drop", payload=pl)).new_state, rnd, _sig(rnd).hex())
        if not state.data.get("ended"):
            return module, state
    raise AssertionError("no round in sixty gives a board that is still open after three moves")


def _served_as_timed_out(state: SessionState, started: str | None = None) -> dict:
    """The table's data as a relay serves it with the turn's start long ago: by the served clock the move ran out."""
    old = started or (datetime.now(UTC) - timedelta(seconds=LIMIT + 60)).isoformat()
    return {**state.data, "turn_started_at": old}


def _entries(state: SessionState, last_round: int | None = None) -> list[dict]:
    """The signed drops of the log. `last_round`: the round the last one names (as signed), in place of the played one."""
    out = [{"action": "drop", "sender": m["by"], "payload": {"channel": m["channel"], "round": m["round"], "gate": m["gate"]}}
           for m in state.data["moves"]]
    if last_round is not None:
        out[-1]["payload"]["round"] = last_round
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
    recent = NOW_ROUND - 33
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, recent), data["seats"]) != ""
    assert V.signed_timeout_problem({"move_time_limit_s": 30}, recent) == "", "(the same round under a signed 30 s is late)"


def test_h1_no_signed_settings_no_timeout_reveal():
    """A machine that holds no settings it signed for the table has no limit to count from: it never reveals on a clock."""
    module, state = _midway()
    data = _served_as_timed_out(state)
    long_ago = NOW_ROUND - 5000
    assert module.signed_end_problem({**data, KEY: None}, _entries(state, long_ago), data["seats"]) != ""
    assert module.signed_end_problem(data, _entries(state, long_ago), data["seats"]) != ""
    for bad in (None, {}, {"move_time_limit_s": 5}, {"move_time_limit_s": True}, {"move_time_limit_s": "600"}):
        want_ok = bad == {}        # no limit in the signed settings: the game's default applies
        assert (V.signed_timeout_problem(bad, long_ago) == "") is want_ok, bad
    for bad_round in (None, 0, -4, True, "9", 1.5):
        assert V.signed_timeout_problem(SIGNED, bad_round) != ""


def test_h1_a_timeout_shown_by_signed_data_and_this_machines_clock_releases_the_reveal():
    """The honest case still works: the signed limit has passed since the round the last signed drop named, on this
    machine's clock, and the relay says the reveals are owed."""
    module, state = _midway()
    data = _served_as_timed_out(state)
    k = -(-LIMIT // rand.PERIOD_S)
    late = NOW_ROUND - k - 3
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, late), data["seats"]) == ""
    assert module.signed_end_problem({**data, KEY: SIGNED}, _entries(state, NOW_ROUND - k + 3), data["seats"]) != "", \
        "three rounds short of the limit"
    # the relay's word can only add a wait: a table it serves as still on the clock is not revealed into
    on = {**state.data, "turn_started_at": datetime.now(UTC).isoformat()}
    assert module.signed_end_problem({**on, KEY: SIGNED}, _entries(state, late), on["seats"]) != ""
    # served moves this module cannot read are a refusal, never an error
    broken = {**data, "moves": [{"by": "a"}]}
    assert module.signed_end_problem({**broken, KEY: SIGNED}, _entries(state, late), data["seats"]) != ""


def test_h1_a_play_ended_by_signed_drops_needs_no_clock():
    """A real end is shown by the drops alone, with or without signed settings (as before)."""
    import random
    rng = random.Random(11)
    module = V.SpillwayModuleV2()
    commits = {p: {"hash": rand.commit_hash(s, NONCE), "beacon_round": FIRST, "seat": i}
               for i, (p, s) in enumerate(SECRETS.items())}
    state = module.with_beacon(module.initial_state(list(SECRETS), {"rand": {"scope": "sess_x", "commits": commits}}),
                               FIRST, _sig(FIRST).hex())
    rnd = AHEAD
    while not state.data.get("ended"):
        who, gate, free = _gate_of(state)
        rnd += 1
        pl = {"channel": rng.choice([c for c in free if c != gate]), "round": rnd, "gate": gate}
        state = module.with_beacon(module.apply_action(state, SessionAction(
            agent_id=who, action_type="drop", payload=pl)).new_state, rnd, _sig(rnd).hex())
    assert module.signed_end_problem(state.data, _entries(state), state.data["seats"]) == ""
    assert module.signed_end_problem(state.data, _entries(state)[:-1], state.data["seats"]) != ""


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
    turn_witness.note_claim(store, claim)
    assert store.rec[game_settings.KEPT_KEY] == game_settings.settings_sha256(config) and turn_witness.owes(store)
    assert game_settings.kept_settings(store.rec, config) == {"move_time_limit_s": 900, "drops": 8}
    # what the relay writes into the config (the commitments, chat) is not a setting; a changed limit is
    assert game_settings.kept_settings(store.rec, {**config, "rand": {"commits": {"x": 1, "y": 2}}}) is not None
    assert game_settings.kept_settings(store.rec, {**config, "move_time_limit_s": 30}) is None
    assert game_settings.kept_settings({}, config) is None and game_settings.kept_settings(store.rec, None) is None
    turn_witness.note_claim(store, claim, False)             # the join was not taken
    assert game_settings.KEPT_KEY not in store.rec and not turn_witness.owes(store)
    plain = _Store()                                         # a game with no kept secret gets no record written for it
    turn_witness.note_claim(plain, game_settings.claim_of(config, ["creation"]))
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
    before = rand_moves.move_plan(_served(game.MODULE_TYPE, data), "drop", {"channel": 3}, time.time(), kept, cls=game,
                                  check=lambda: "")
    assert isinstance(before, rand_moves.Move), "before any reveal a drop goes"
    refused = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, time.time(), kept, cls=game,
                                   check=lambda: "", ended=lambda rec: "the end is not signed")
    assert isinstance(refused, rand_moves.Refusal) and rand_client.SECRET_SENT not in kept.rec, "nothing left: nothing noted"
    sent = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, time.time(), kept, cls=game,
                                check=lambda: "", ended=lambda rec: "")
    assert sent == rand_moves.Move({"s": "aa" * 32, "nonce": "bb" * 32}) and kept.rec[rand_client.SECRET_SENT] is True
    after = rand_moves.move_plan(_served(game.MODULE_TYPE, data), "drop", {"channel": 3}, time.time(), kept, cls=game,
                                 check=lambda: "")
    assert isinstance(after, rand_moves.Refusal) and "already sent your secret" in after.why
    again = rand_moves.move_plan(_served(game.MODULE_TYPE), "reveal", {}, time.time(), kept, cls=game,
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
