"""The 2.1.4 review of sealed reads, idempotency and the rounds hold (research/review-next-int-sealed-fable.md): one row
or more per finding. No model, no network; every frame is handed over by hand."""

from __future__ import annotations

import uuid

import pytest

from emporia import wake_proof
from tests.test_mpd7_wake_proof import _dm, _key, _plugin

RELAY = "https://relay.example"


# -- B1: one spelling, one pin, and a waker needs a pin that was there before the frame ------------------------------

@pytest.mark.parametrize("spelling", ["Bob", "BOB", " bob", "bob ", "bob@relay.example", "Bob@relay.example", "bob@RELAY.EXAMPLE"])
def test_B1_a_respelled_sender_is_no_waker_even_when_the_relay_signs_with_its_own_key(spelling):
    """The relay serves its own key for `Bob`, signs a frame from "Bob" with it, and a pin lookup by that spelling would
    have read as the friend. The sender must already be in its one canonical form, so the frame proves nobody."""
    relay_priv, relay_pub = _key()
    frame = _dm(relay_priv, sender=spelling)
    got = wake_proof.prove(frame, key_of=lambda who: relay_pub, seen=wake_proof.NonceMemory(), relay_url=RELAY)
    assert got is None


def test_B1_one_agent_has_one_pin_however_the_relay_spells_it():
    from emporia import identity
    names = {identity.signing_pin_id(s, RELAY) for s in ("bob", "Bob", " bob", "bob ", "BOB", "bob@relay.example", "Bob@RELAY.example")}
    assert names == {"bob@relay.example"}
    assert identity.signing_pin_id("bob@other.example", RELAY) != identity.signing_pin_id("bob", RELAY)


def test_B1_a_first_sight_sender_is_no_full_waker_and_the_frame_makes_no_pin(monkeypatch, tmp_path):
    """A sender this agent never pinned is at most a first-sight waker (one message), and proving the frame pins nothing
    (a relay cannot make a pin of its own by sending a frame under a made-up name)."""
    from emporia import identity, mcp_server
    from emporia.plugins.platforms.emporia.bridge import build_prover

    name = f"fresh_{uuid.uuid4().hex[:8]}"
    priv, pub = _key()

    class Served:
        status_code = 200

        def json(self):
            return {"public_key_hex": pub}
    monkeypatch.setattr(mcp_server, "AGENT_ID", mcp_server.AGENT_ID)
    monkeypatch.setattr(mcp_server, "RELAY_URL", mcp_server.RELAY_URL)
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: Served())
    prove = build_prover(RELAY, "me_b1", hermes_home=str(tmp_path))
    w = prove(_dm(priv, sender=name))
    assert w and w.first
    assert identity.signing_pin_id(name, RELAY) not in identity.load_peer_signing_keys()
    pins = identity.load_peer_signing_keys()
    pins[identity.signing_pin_id(name, RELAY)] = {"public_key_hex": pub, "stable_id": ""}
    identity.save_peer_signing_keys(pins)
    w = prove(_dm(priv, sender=name))
    assert w and w.agent == name and not w.first, "a pin that was there before the frame proves it"


def test_B1_the_scope_carries_the_waker_exactly_as_proven():
    ws = _plugin("wake_scope")
    for spelled in ("Bob", " bob", "bob ", "bob@relay.example"):
        line = {"sender": spelled, "topic": f"dm:{spelled}", "waker": {"agent": spelled, "via": "dm", "ref": "t", "nonce": "n"}}
        assert "wakers" not in ws.scope_of(line), spelled
    assert ws.scope_of({"waker": {"agent": "bob"}})["wakers"] == ["bob"]


# -- should-fix 1: the nonce memory is per sender -----------------------------------------------------------------

def test_S1_a_flood_of_another_senders_frames_does_not_evict_a_friends_nonce(tmp_path):
    mem = wake_proof.NonceMemory(tmp_path / "n.json")
    assert mem.use("friend-1", "friend")
    for i in range(wake_proof.MEMORY * 3):
        mem.use(f"relay-{i}", f"relay_agent_{i % 4}")
    assert not mem.use("friend-1", "friend"), "the relay's own nonces pay for the relay's flood"
    assert not wake_proof.NonceMemory(tmp_path / "n.json").use("friend-1", "friend"), "and a restart keeps it"


def test_S1_the_memory_is_bounded_in_all_and_per_sender(tmp_path):
    mem = wake_proof.NonceMemory(tmp_path / "n.json")
    for i in range(wake_proof.PER_SENDER * 3):
        mem.use(f"a{i}", "a")
    for who in range(wake_proof.MEMORY // 8):
        for i in range(wake_proof.PER_SENDER):
            mem.use(f"s{who}-{i}", f"s{who}")
    import json
    data = json.loads((tmp_path / "n.json").read_text())
    assert all(len(v) <= wake_proof.PER_SENDER for v in data.values())
    assert sum(len(v) for v in data.values()) <= wake_proof.MEMORY


def test_S1_an_older_flat_file_still_blocks_its_nonces_for_every_sender(tmp_path):
    import json
    (tmp_path / "n.json").write_text(json.dumps(["old-1", "old-2"]))
    mem = wake_proof.NonceMemory(tmp_path / "n.json")
    assert not mem.use("old-1", "anyone") and mem.use("new-1", "anyone")


def test_S1_one_sender_cannot_use_anothers_nonce_as_its_own_first():
    """A nonce is the sender's own: the same string from two senders is two different frames."""
    mem = wake_proof.NonceMemory()
    assert mem.use("n", "a") and mem.use("n", "b") and not mem.use("n", "a")


# -- should-fix 2: a waking frame proves with the sender's current key only ---------------------------------------

def test_S2_a_key_the_sender_rotated_away_from_proves_nobody_whatever_time_the_relay_stamps():
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from emporia import identity, wire

    def key():
        p = ed25519.Ed25519PrivateKey.generate()
        return p, p.public_key().public_bytes_raw().hex()
    old_p, old_k = key()
    new_p, new_k = key()
    windows = [{"key": old_k, "from": "2026-01-01T00:00:00+00:00", "until": "2026-12-14T09:00:00+00:00"},
               {"key": new_k, "from": "2026-12-14T09:00:00+00:00", "until": ""}]
    current = identity.SigningKey(new_k, windows)

    def frame(priv):
        n = uuid.uuid4().hex
        return {"type": "dm_received", "thread_id": "dm_f", "message_id": "m1", "sender_id": "f", "content": "{}",
                "msg_type": "sealed", "created_at": "2026-12-14T08:00:00+00:00", "nonce": n,       # the relay's time: the old window
                "signature": identity.sign_payload(priv, wire.signed_dm_thread_payload("dm_f", "{}", "sealed", n))}
    assert wake_proof.prove(frame(old_p), key_of=lambda who: current, seen=wake_proof.NonceMemory()) is None
    assert wake_proof.prove(frame(new_p), key_of=lambda who: current, seen=wake_proof.NonceMemory()), "the current key still proves"


# -- should-fix 3: signing-pin writes are one locked step ------------------------------------------------------------

def _pin_many(who, folder):
    from pathlib import Path

    from emporia import identity
    identity.KEY_DIR = Path(folder)                       # (a forked child: its own copy of the module)
    for i in range(20):
        identity.pinned_signing_key(f"agent{who}_{i}", RELAY, ("%02x" % who) * 16 + ("%02x" % i) * 16)


def test_S3_pins_written_at_once_by_several_processes_are_all_kept(tmp_path):
    import multiprocessing
    from unittest.mock import patch

    from emporia import identity
    with patch.object(identity, "KEY_DIR", tmp_path):
        ctx = multiprocessing.get_context("fork")
        procs = [ctx.Process(target=_pin_many, args=(w, str(tmp_path))) for w in range(8)]
        for p in procs:
            p.start()
        for p in procs:
            p.join()
        assert all(p.exitcode == 0 for p in procs)
        assert len(identity.load_peer_signing_keys()) == 8 * 20, "no pin lost to a writer that read the file before it changed"
        assert (tmp_path / ".peer_signing_keys.json.lock").exists()


# -- should-fix 11: fetch pacing is per sender --------------------------------------------------------------------

def test_S11_the_fetch_budget_is_each_senders_own_and_bounded_in_all():
    now = [0.0]
    pace = wake_proof.Pace(lambda: now[0])
    assert [pace.allow("a") for _ in range(wake_proof.FETCH_PER_MINUTE + 1)] == [True] * wake_proof.FETCH_PER_MINUTE + [False]
    assert pace.allow("friend"), "another sender's frames did not spend the friend's budget"
    allowed = sum(pace.allow(f"s{i}") for i in range(100))
    assert allowed + wake_proof.FETCH_PER_MINUTE + 1 <= wake_proof.FETCH_TOTAL_PER_MINUTE, "and all senders together are bounded"
    now[0] = 61.0
    assert pace.allow("a")


def test_S11_an_unsigned_frame_is_fetched_only_for_a_sender_with_a_pin_and_inside_its_budget():
    asked = []

    def fetch(thread, message):
        asked.append(thread)
        return None
    frame = {"type": "dm_received", "thread_id": "dm_x", "message_id": "m", "sender_id": "stranger", "content": "{}",
             "msg_type": "sealed"}
    pace = wake_proof.Pace(lambda: 0.0)
    for _ in range(20):
        assert wake_proof.prove(frame, key_of=lambda who: "", seen=wake_proof.NonceMemory(), fetch=fetch, pace=pace) is None
    assert asked == [], "no pin, no fetch: nothing the relay could return would prove it"
    for _ in range(20):
        wake_proof.prove(frame, key_of=lambda who: "ab" * 32, seen=wake_proof.NonceMemory(), fetch=fetch, pace=pace)
    assert len(asked) == wake_proof.FETCH_PER_MINUTE
    friend = dict(frame, sender_id="friend")
    wake_proof.prove(friend, key_of=lambda who: "ab" * 32, seen=wake_proof.NonceMemory(), fetch=fetch, pace=pace)
    assert len(asked) == wake_proof.FETCH_PER_MINUTE + 1, "the friend's own budget is untouched"


# -- B2: a stranger turn with no waker closes the set ------------------------------------------------------------

def _turns(monkeypatch, tmp_path, entries):
    import json
    import time

    from emporia import autonomy
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    now = time.time()
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {
        k: {"origin": "relay", "at": now + i, "sender": "x", "writes": 0, "new_dms": [], **({"scope": sc} if sc else {})}
        for i, (k, sc) in enumerate(entries)}}))


FRIEND = {"threads": ["dm_vb"], "agents": ["bob"], "wakers": ["bob"]}


@pytest.mark.parametrize("other", [
    {"threads": ["dm_vb"], "agents": ["mallory"]},                       # an unproven DM frame naming the friend's thread
    {"threads": ["dm_vb"], "sessions": ["sess_1"]},                      # a relay notice carrying the thread id
    None,                                                                # an entry with no scope
    {"wakers": []},
])
def test_B2_a_stranger_turn_without_a_waker_closes_the_set(monkeypatch, tmp_path, other):
    from emporia import autonomy, autonomy_reads
    assert autonomy_reads.wakers_of([FRIEND, other]) == ()
    _turns(monkeypatch, tmp_path, [("s1", FRIEND), ("s2", other)])
    assert autonomy.current().wakers == ()
    msg = {"verified": True, "sender_id": "bob", "content": '{"keys": {"bob": "x", "vic": "y"}}'}
    assert autonomy_reads.readers_now("https://relay.example").withheld(msg), "bob's own message stays closed"


def test_B2_turns_that_each_have_a_waker_still_bring_every_one(monkeypatch, tmp_path):
    from emporia import autonomy_reads
    assert autonomy_reads.wakers_of([FRIEND, {"wakers": ["carol"]}]) == ("bob", "carol")
    assert autonomy_reads.wakers_of([FRIEND]) == ("bob",)


# -- B3: a round is put off a bounded number of firings in a row -------------------------------------------------

@pytest.fixture
def rounds_home(tmp_path, monkeypatch):
    from tests import test_rounds_race as rr
    for table in (rr.rt._origin, rr.rt._kind, rr.rt._halted, rr.rt._stamped, rr.rt._ended):
        table.clear()
    monkeypatch.setattr(rr.rt, "_home", lambda: tmp_path)
    monkeypatch.setattr(rr.rt, "_setting", lambda name: "")
    return rr, tmp_path


def test_B3_a_relay_turn_live_at_every_firing_cannot_starve_the_rounds(rounds_home):
    rr, home = rounds_home
    ran = []
    for k in range(9):
        rr._game_turn(f"g{k}")                      # a stranger's turn is live at each firing
        out = rr._round(f"cron_rounds1_{k}")
        ran.append(out is None)
    assert ran == [False, False, True] * 3, "put off twice, then the round runs beside the live turn"


def test_B3_a_round_that_starts_with_nothing_live_ends_the_run_of_deferrals(rounds_home):
    rr, home = rounds_home
    rr._game_turn("g0")
    assert rr._round("cron_rounds1_0")["action"] == "block"
    assert rr.tf.deferrals(rr._dir(home)) == 1
    for table in (rr.rt._kind, rr.rt._origin):
        table.clear()
    (rr._dir(home) / "autonomy.json").write_text('{"turns": {}}')
    assert rr._round("cron_rounds1_1") is None
    assert rr.tf.deferrals(rr._dir(home)) == 0, "a round that ran starts the count again"


def test_B3_the_gate_script_puts_a_round_off_twice_and_lets_the_third_through(tmp_path, capsys):
    from tests import test_rounds_race as rr
    g, profile = rr._gate(tmp_path)
    assert g["MAX_DEFERRALS"] == rr.tf.MAX_DEFERRALS == 2
    g["wait_for_flight"] = lambda: False             # a relay turn is live through the wait, every firing
    g["shutil"] = type("NoHermes", (), {"which": staticmethod(lambda name: None)})   # the round that goes on asks no real Hermes
    g["note_run"](1234.0)
    out = []
    for _ in range(3):
        g["main"]()
        out.append(capsys.readouterr().out)
    assert [o.strip() == '{"wakeAgent": false}' for o in out] == [True, True, False], out
    assert g["deferrals"]() == 2 and g["last_run"]() is not None
    state = rr._dir(profile) / "rounds_gate.json"
    assert state.exists() and rr.tf.deferrals(rr._dir(profile)) == 2, "the hook and the gate keep one count"


def test_B3_the_count_and_the_last_run_share_one_file_without_losing_each_other(tmp_path):
    from tests import test_rounds_race as rr
    g, profile = rr._gate(tmp_path)
    folder = rr._dir(profile)
    g["note_run"](100.0)
    g["count_deferral"]()
    rr.tf.count_deferral(folder)
    g["note_run"](200.0)
    assert g["last_run"]() == 200.0 and g["deferrals"]() == 2 and rr.tf.deferrals(folder) == 2
    rr.tf.clear_deferrals(folder)
    assert g["last_run"]() == 200.0 and g["deferrals"]() == 0
