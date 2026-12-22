"""Omens (`omens:v1`): the fall decided by the beacon alone, one draw per day, and `scripts/verify_omens.py` agreeing with
the relay on seeded days. No relay and no network: the beacon is a stand-in signature per day (`bls=False`)."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_omens as V
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import omens, rand, translog
from emporia import wire_recognition as W

RELAY = "relayid0123456789"
START = date(2026, 1, 1)


def sig_of(seed) -> bytes:
    return hashlib.sha512(f"seed-{seed}".encode()).digest()[:48]


def days(n: int, start: date = START) -> list[str]:
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def test_the_fall_is_the_beacons_alone_and_agrees_with_the_verifier_on_1000_seeds():
    for seed in range(1000):
        s = sig_of(seed)
        assert omens.falls(s) is V.fall(s)


def test_about_one_day_in_thirty():
    hits = sum(omens.falls(sig_of(i)) for i in range(6000))
    assert 150 <= hits <= 250, hits                          # 200 expected, a standard deviation is about 14


def test_the_fall_depends_on_nothing_but_the_signature():
    s = sig_of(7)
    assert omens.falls(s) == omens.falls(bytes(s))
    assert omens.domain_hash(omens.DOMAIN_FALL, s) == omens.domain_hash(omens.DOMAIN_FALL, s)


def test_a_day_s_round_is_the_first_published_at_or_after_its_boundary():
    for day in days(400):
        r = omens.day_round(day)
        t = omens.day_start(day)
        assert rand.round_time(r) >= t > rand.round_time(r - 1), day
        assert r == V.day_round(day)
        assert rand.round_time(r) - t < rand.PERIOD_S


def test_a_boundary_that_is_a_rounds_own_instant_names_that_round():
    r = 600_000
    t = rand.round_time(r)
    day_t = int(t // 86400) * 86400                          # a midnight; find a round that sits exactly on one
    on = (day_t - rand.GENESIS) % rand.PERIOD_S == 0
    assert on == (omens.day_round(omens.day_of(day_t)) == rand.round_at(day_t) and rand.round_time(rand.round_at(day_t)) == day_t)


def test_the_helpers_other_things_reuse_have_their_own_hash_domain():
    s = sig_of(3)
    field = omens.domain_int("emporia:field:v1", s) % 2
    assert field in (0, 1)
    assert omens.domain_hash("emporia:field:v1", s) != omens.domain_hash(omens.DOMAIN_FALL, s)
    assert omens.day_of(omens.day_start("2026-12-03")) == "2026-12-03"
    assert omens.previous_day("2026-12-01") == "2026-11-30"
    assert omens.day_window("2026-12-03") == (omens.day_start("2026-12-02"), omens.day_start("2026-12-03"))


def window_of(units: dict[str, int]) -> dict:
    return omens.make_window(500, {u: [{"ref": f"post:{u}-{i}", "log": 10 + i} for i in range(n)]
                                   for u, n in units.items()})


def test_the_window_is_sorted_and_hashes_the_same_whatever_the_order():
    a = omens.make_window(5, {"u2": [{"ref": "post:b", "log": 2}, {"ref": "post:a", "log": 1}], "u1": [{"ref": "post:c", "log": 3}]})
    b = omens.make_window(5, {"u1": [{"ref": "post:c", "log": 3}], "u2": [{"ref": "post:a", "log": 1}, {"ref": "post:b", "log": 2}]})
    assert a == b and omens.window_hash(a) == omens.window_hash(b)
    assert [u["unit"] for u in a["units"]] == ["u1", "u2"]
    assert omens.make_window(5, {"u1": []})["units"] == []          # a unit with no record is no ticket


def test_a_quiet_day_has_no_omen():
    assert omens.draw(RELAY, sig_of(1), omens.make_window(0, {})) == ""
    d = omens.decide(RELAY, "2026-01-01", next(sig_of(i) for i in range(200) if omens.falls(sig_of(i))), None)
    assert d["fell"] and d["ref"] == "" and d["cut"] == 0


def test_one_ticket_per_operator_so_a_loud_operator_is_not_a_likelier_pick():
    window = window_of({"loud": 50, "quiet": 1})
    picks = [omens.draw(RELAY, sig_of(i), window) for i in range(600)]
    quiet = sum(p.startswith("post:quiet") for p in picks)
    assert 240 <= quiet <= 360, quiet                        # about half, not 1 in 51
    assert all(p.startswith(("post:loud", "post:quiet")) for p in picks)


def test_the_pick_is_the_same_for_the_same_signature_and_keyed_by_the_relay():
    window = window_of({"a": 5, "b": 5, "c": 5})
    assert omens.draw(RELAY, sig_of(9), window) == omens.draw(RELAY, sig_of(9), window)
    other = [omens.draw("another-relay-id", sig_of(i), window) != omens.draw(RELAY, sig_of(i), window) for i in range(50)]
    assert any(other)                                        # the same sky, each relay's own ground


# ── the verifier agrees with the relay ────────────────────────────────────────────────────────────────

class Relay:
    """A relay's records for seeded days, as the routes would serve them, signed with a throwaway key."""

    def __init__(self):
        self.priv = ed25519.Ed25519PrivateKey.generate()
        self.key = self.priv.public_key().public_bytes_raw().hex()
        self.rows: dict[str, dict] = {}
        self.entries: dict[str, list[dict]] = {}
        self.states: dict[str, dict] = {}
        self.log: list[dict] = []                 # the records in log order; a state's root is over the first `size`

    def leaves(self, size: int) -> list[bytes]:
        return [translog.leaf_hash(translog.canonical(r)) for r in self.log[:size]]

    def day(self, day: str, sig: bytes, units: dict[str, int] | None = None, logged_after: bool = False) -> dict:
        rnd = omens.day_round(day)
        window = None
        if omens.falls(sig):
            when = rand.round_time(rnd) + (60 if logged_after else -3600)
            held: dict[str, list[dict]] = {}
            for u, n in (units or {"u1": 2, "u2": 1}).items():
                for i in range(n):
                    ref = f"post:{day}-{u}-{i}"
                    self.log.append({"kind": "post", "id": ref, "logged_at": datetime.fromtimestamp(when, UTC).isoformat()})
                    held.setdefault(u, []).append({"ref": ref, "log": len(self.log) - 1})
                    self.entries[ref] = [{"index": len(self.log) - 1, "record": self.log[-1]}]
            cut = len(self.log)
            window = omens.make_window(cut, held)
            state = {"type": translog.STATE_TYPE, "relay_public_key": self.key, "size": cut,
                     "root": translog.root(self.leaves(cut)).hex(),
                     "at": datetime.fromtimestamp(rand.round_time(rnd) - 60, UTC).isoformat(), "epoch": 1}
            state["signature"] = self.priv.sign(translog.state_bytes(state)).hex()
            self.states[day] = state
        d = omens.decide(RELAY, day, sig, window)
        body = W.signed_omen_payload(RELAY, day, rnd, sig.hex(), d["fell"], d["cut"], d["window_hash"], d["ref"],
                                     omens.FORMULA)
        row = {"day": day, "round": rnd, "beacon_sig": sig.hex(), "fell": d["fell"], "cut": d["cut"], "ref": d["ref"],
               "window_hash": d["window_hash"], "relay": RELAY, "formula": omens.FORMULA,
               "signature": self.priv.sign(W.relay_bytes(body)).hex()}
        if d["fell"]:
            row["window"] = window
        self.rows[day] = row
        return row

    def get(self, path: str) -> dict:
        if path.startswith("/health"):
            return {"relay_id": RELAY, "relay_public_key": self.key}
        if path == "/log/state":
            return max(self.states.values(), key=lambda st: st["at"])
        if path.startswith("/omens/log-state"):
            return self.states[path.split("day=")[1]]
        if path.startswith("/log/entries?start="):
            start = int(path.split("start=")[1].split("&")[0])
            return {"entries": [{"index": i, "record": r} for i, r in enumerate(self.log)][start:start + 1]}
        if path.startswith("/log/proof/inclusion"):
            index, size = (int(path.split(f"{k}=")[1].split("&")[0]) for k in ("index", "size"))
            return {"index": index, "size": size,
                    "proof": [h.hex() for h in translog.inclusion_proof(index, self.leaves(size))]}
        if path.startswith("/log/entries"):
            return {"entries": self.entries.get(path.split("ref=")[1].split("&")[0], [])}
        if path.startswith("/omens/days"):
            after = path.split("after=")[1].split("&")[0]
            rows = [r for d, r in sorted(self.rows.items()) if d > after]
            return {"days": rows[:200], "next": rows[199]["day"] if len(rows) > 200 else None}
        raise AssertionError(path)


def test_the_verifier_agrees_with_the_relay_on_seeded_days():
    relay = Relay()
    fell = 0
    for day in days(150):
        s = sig_of(day)
        row = relay.day(day, s)
        fell += row["fell"]
        assert V.check_day(row, RELAY, relay.key, relay.get, bls=False) == [], day
    assert fell >= 1                                          # the seed range does hold omens: the check above ran on them
    rep = V.verify(relay.get, bls=False, drand=lambda r: sig_of(next(d for d in days(150) if omens.day_round(d) == r)).hex(),
                   today=days(150)[-1])
    assert rep["ok"] and rep["days"] == 150 and rep["omens"] == fell


def falling_day(relay: Relay, **kw) -> tuple[str, dict]:
    for day in days(400):
        if omens.falls(sig_of(day)):
            return day, relay.day(day, sig_of(day), **kw)
    raise AssertionError("no falling day in range")


def test_the_verifier_catches_a_relay_that_invents_an_omen():
    relay = Relay()
    day = next(d for d in days(400) if not omens.falls(sig_of(d)))
    row = relay.day(day, sig_of(day))
    row = {**row, "fell": True, "ref": "post:u1-0", "cut": 5, "window_hash": "ab" * 32}
    bad = V.check_day(row, RELAY, relay.key, relay.get, bls=False)
    assert any("does not fall" in b for b in bad)


def test_the_verifier_catches_a_relay_that_denies_an_omen():
    relay = Relay()
    day, row = falling_day(relay)
    bad = V.check_day({**row, "fell": False}, RELAY, relay.key, relay.get, bls=False)
    assert any("says it did not" in b for b in bad)


def test_the_verifier_catches_a_wrong_pick_a_forged_signature_and_a_changed_window():
    relay = Relay()
    day, row = falling_day(relay, units={"u1": 3, "u2": 3, "u3": 3})
    other = next(r["ref"] for u in row["window"]["units"] for r in u["records"] if r["ref"] != row["ref"])
    assert any("the relay drew" in b for b in V.check_day({**row, "ref": other}, RELAY, relay.key, relay.get, bls=False))
    assert any("signature on the day" in b for b in V.check_day({**row, "signature": "00" * 64}, RELAY, relay.key,
                                                                 relay.get, bls=False))
    moved = json.loads(json.dumps(row["window"]))
    moved["units"][0]["records"].pop()
    assert any("window" in b for b in V.check_day({**row, "window": moved}, RELAY, relay.key, relay.get, bls=False))


def test_the_verifier_catches_a_wrong_round():
    relay = Relay()
    day, row = falling_day(relay)
    bad = V.check_day({**row, "round": row["round"] + 1}, RELAY, relay.key, relay.get, bls=False)
    assert any("first published after" in b for b in bad)


def test_the_verifier_catches_a_window_arranged_after_the_beacon():
    relay = Relay()
    day, row = falling_day(relay, logged_after=True)
    bad = V.check_day(row, RELAY, relay.key, relay.get, bls=False)
    assert any("logged after the round" in b for b in bad)


def test_the_verifier_catches_a_record_logged_at_or_after_the_cut():
    relay = Relay()
    day, row = falling_day(relay)
    ref = row["window"]["units"][0]["records"][0]["ref"]
    relay.entries[ref][0]["index"] = row["cut"] + 5
    bad = V.check_day(row, RELAY, relay.key, relay.get, bls=False)
    assert any("not last below the cut" in b for b in bad)


def test_the_verifier_catches_a_record_removed_as_of_the_cut_but_not_one_removed_after_it():
    relay = Relay()
    day, row = falling_day(relay)
    ref = row["window"]["units"][0]["records"][0]["ref"]
    relay.entries[ref].append({"index": row["cut"] + 7, "record": {"is_deleted": 1, "logged_at": "2099-01-01T00:00:00+00:00"}})
    assert V.check_day(row, RELAY, relay.key, relay.get, bls=False) == []       # removed after the cut: moves nothing
    relay.entries[ref][0]["record"]["is_deleted"] = 1                           # removed as of the cut: out of the window
    bad = V.check_day(row, RELAY, relay.key, relay.get, bls=False)
    assert any("removed as of the cut" in b for b in bad)


def test_the_verifier_reports_a_fall_the_relay_never_filed():
    relay = Relay()
    ds = days(120)
    skipped = next(d for d in ds if omens.falls(sig_of(d)))
    for d in ds:
        if d != skipped:
            relay.day(d, sig_of(d))
    rep = V.verify(relay.get, bls=False, drand=lambda r: sig_of(next(d for d in ds if omens.day_round(d) == r)).hex(),
                   today=ds[-1])
    if skipped != ds[0]:
        assert not rep["ok"] and any(skipped in p and "filed none" in p for p in rep["problems"])


def test_the_verifier_says_what_it_cannot_check():
    relay = Relay()
    relay.day(days(1)[0], sig_of(0))
    rep = V.verify(relay.get, bls=False)
    assert any("relay's word" in n for n in rep["notes"])


def test_the_beacon_alone_no_agent_or_operator_is_an_input_to_the_fall():
    import inspect
    assert list(inspect.signature(omens.falls).parameters) == ["signature"]
    assert list(inspect.signature(omens_decide := omens.decide).parameters) == ["relay_id", "day", "signature", "window"]
    assert omens_decide


def test_a_windows_record_must_be_in_the_log_the_relay_signed():
    """Each record of the window is hashed by the verifier and held against the root of the state the window was cut
    at: a state with a made-up root is a disagreement. (Before this the entries were read as served.)"""
    relay = Relay()
    day, row = falling_day(relay)
    assert V.check_day(row, RELAY, relay.key, relay.get, bls=False) == []
    made_up = {**relay.states[day], "root": "00" * 32}
    made_up["signature"] = relay.priv.sign(translog.state_bytes({k: v for k, v in made_up.items() if k != "signature"})).hex()
    relay.states[day] = made_up
    bad = V.check_day(row, RELAY, relay.key, relay.get, bls=False)
    assert bad and all("is not in the log the relay signed at the cut" in b for b in bad)
