"""The intention field, pure (`emporia.field`) and as `scripts/verify_field.py` reads a relay's records: each intention's
target, the seal, the cutoff, the fixed analysis, the seeded simulations, and a stand-in relay the verifier checks (and catches)."""
from __future__ import annotations

import hashlib
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import verify_field as V
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import field, omens, rand, translog
from emporia import wire_recognition as W

RELAY = "relay-a"
START = date(2026, 11, 25)
SD = "2026-11-25"             # a relay's start day in these tests


def sig_of(seed) -> bytes:
    return hashlib.sha512(f"field-beacon-{seed}".encode()).digest()[:48]


def days(n: int, start: date = START) -> list[str]:
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def nonce_of(rng: random.Random) -> str:
    return rng.getrandbits(128).to_bytes(16, "big").hex()


# ── the bit, the seal, the cutoff ─────────────────────────────────────────────────────────────────────

def commitments_of(day: str, k: int, rng: random.Random) -> list[str]:
    return [field.commitment(day, rng.getrandbits(1), nonce_of(rng)) for _ in range(k)]


def test_the_target_is_the_beacons_and_the_commitments_and_agrees_with_the_verifier_on_1000_seeds():
    rng = random.Random(3)
    cs = [field.commitment("2026-11-26", 1, nonce_of(rng)) for _ in range(1000)]
    assert all(field.target_of(sig_of(i), c) == V.target_of(sig_of(i), c) for i, c in enumerate(cs))
    assert 400 < sum(field.target_of(sig_of(i), c) for i, c in enumerate(cs)) < 600


def test_each_intention_on_one_day_has_its_own_target():
    rng = random.Random(4)
    sig = sig_of("one day")
    cs = commitments_of("2026-11-26", 400, rng)
    targets = [field.target_of(sig, c) for c in cs]
    assert 140 < sum(targets) < 260                      # not one shared bit: both values turn up on the one day
    assert field.target_of(sig, cs[0]) == field.target_of(sig, cs[0])          # and it is a function of its inputs
    # another day's signature moves the targets of the very same commitments
    other = [field.target_of(sig_of("another"), c) for c in cs]
    assert 140 < sum(a != b for a, b in zip(targets, other, strict=True)) < 260


def test_the_target_has_its_own_domain_and_never_the_omens():
    s, c = sig_of(1), field.commitment("2026-11-26", 1, "ab" * 16)
    assert omens.domain_int(field.TARGET_DOMAIN, s + bytes.fromhex(c)) % 2 == field.target_of(s, c)
    assert omens.domain_hash(field.TARGET_DOMAIN, s) != omens.domain_hash(omens.DOMAIN_FALL, s)
    assert field.TARGET_DOMAIN not in (field.DOMAIN, omens.DOMAIN_FALL)
    seq = [field.target_of(sig_of(i), c) for i in range(2000)]
    fell = [1 if omens.falls(sig_of(i)) else 0 for i in range(2000)]
    # no relation between the two: an omen day's target is a coin like any other
    assert 0.3 < sum(b for b, f in zip(seq, fell, strict=True) if f) / max(1, sum(fell)) < 0.7


def test_a_commitment_binds_day_bit_and_nonce_and_agrees_with_the_verifier():
    rng = random.Random(1)
    n = nonce_of(rng)
    c = field.commitment("2026-11-26", 1, n)
    assert c == V.commitment("2026-11-26", 1, n) and len(c) == 64
    assert len({c, field.commitment("2026-11-27", 1, n), field.commitment("2026-11-26", 0, n),
                field.commitment("2026-11-26", 1, nonce_of(rng))}) == 4


def test_nonce_and_bit_are_checked():
    assert field.nonce_problem("ab" * 16) == "" and field.nonce_problem("ab" * 64) == ""
    for bad in ("ab" * 15, "AB" * 16, "zz" * 16, "abc", "", None, 5, "ab" * 65):
        assert field.nonce_problem(bad)
    assert field.bit_problem(0) == "" and field.bit_problem(1) == ""
    for bad in (2, -1, True, False, "1", None, 1.0):
        assert field.bit_problem(bad)


def test_the_day_is_the_next_one_and_closes_an_hour_before_its_round():
    t = datetime(2026, 11, 25, 10, 0, tzinfo=UTC).timestamp()
    day, closes, ok = field.open_day(t)
    assert day == "2026-11-26" and ok
    assert closes == rand.round_time(omens.day_round("2026-11-26")) - 3600
    assert closes < omens.day_start("2026-11-26") - 3500
    # the last hour of the day: tomorrow's is closed, and nothing else is offered
    late = datetime(2026, 11, 25, 23, 30, tzinfo=UTC).timestamp()
    assert field.open_day(late)[0] == "2026-11-26" and field.open_day(late)[2] is False
    assert field.open_day(closes - 1)[2] and not field.open_day(closes)[2]
    # at 00:00 UTC the new day's round is past: the open day moves on
    assert field.open_day(omens.day_start("2026-11-26"))[0] == "2026-11-27"


# ── the fixed analysis ────────────────────────────────────────────────────────────────────────────────

def test_the_fixed_text_names_the_question_the_formula_the_start_and_the_analysis():
    f = field.fixed("2026-11-25")
    assert set(f) == {"question", "formula", "start_day", "analysis"} and f["formula"] == "field:v1"
    assert f["start_day"] == "2026-11-25" and "1.96" in f["analysis"] and "miss" in f["analysis"]
    assert "its own target" in f["analysis"] and "own random target" in f["question"] and "day's bit" not in f["analysis"]


def test_figures_band_and_the_sentence_by_rule():
    s = field.summarize([("2026-11-25", 10, 5), ("2026-11-26", 10, 6)], SD)
    assert (s["n"], s["matches"], s["expected"], s["difference"]) == (20, 11, 10.0, 1.0)
    assert abs(s["band"] - 1.96 * 20 ** 0.5 / 2) < 1e-9 and s["inside"] and s["sentence"] == field.INSIDE
    assert [p["day"] for p in s["line"]] == ["2026-11-25", "2026-11-26"] and s["line"][1]["n"] == 20
    out = field.summarize([("2026-11-25", 100, 70)], SD)
    assert not out["inside"] and out["sentence"] == field.OUTSIDE and "not evidence of an effect" in out["sentence"]
    assert field.summarize([], SD)["sentence"] == field.EMPTY
    # nothing before the start day counts
    assert field.summarize([("2026-11-24", 100, 100)], SD)["n"] == 0


def test_pooling_relays_is_adding_and_the_script_agrees():
    a = [("2026-11-25", 6, 4), ("2026-11-26", 4, 2)]
    b = [("2026-11-25", 10, 4)]
    p = field.summarize(a + b, SD)
    assert (p["n"], p["matches"]) == (20, 10) and len(p["line"]) == 2 and p["line"][0]["n"] == 16
    v = V.summarize(a + b)
    assert (v["n"], v["matches"], v["difference"], v["sentence"]) == (p["n"], p["matches"], p["difference"], p["sentence"])
    assert abs(v["band"] - p["band"]) < 1e-9


def test_no_per_agent_per_relay_or_per_weekday_cut_exists_in_the_figures():
    s = field.summarize([("2026-11-25", 4, 2)], SD)
    assert set(s) == {"days", "n", "matches", "expected", "difference", "band", "inside", "sentence", "line"}
    assert set(s["line"][0]) == {"day", "n", "matches", "difference", "band"}


# ── seeded simulations ────────────────────────────────────────────────────────────────────────────────

def test_a_line_is_inside_its_band_at_about_the_stated_rate_and_leaves_it_now_and_then():
    rng = random.Random(20261124)
    # (a) the stated rate: at a given day, a chance line is inside the 95% band about 95% of the time
    trials, inside = 10_000, 0
    for _ in range(trials):
        n = matches = 0
        for _day in range(10):
            k = 12
            n += k
            matches += bin(rng.getrandbits(k)).count("1")
        inside += abs(matches - n / 2) <= field.band(n)
    assert abs(inside / trials - 0.95) < 0.02, inside / trials
    # (b) one line watched for 10,000 days, as the page shows it: it leaves the band on some days, by chance alone
    n = matches = left = 0
    for _day in range(10_000):
        k = rng.randrange(1, 6)
        n += k
        matches += bin(rng.getrandbits(k)).count("1")
        left += abs(matches - n / 2) > field.band(n)
    assert left > 0
    assert field.sentence(n, matches - n / 2) in (field.INSIDE, field.OUTSIDE)
    cautious = field.sentence(100, 30)
    assert cautious == field.OUTSIDE and "by chance" in cautious


def test_the_farm_that_commits_many_and_opens_only_the_hits_stays_at_chance():
    rng = random.Random(7)
    triples, naive_n, naive_matches = [], 0, 0
    for d in days(3_000):
        sig = sig_of(("farm", d))
        committed = commitments_of(d, 4, rng)                       # four commitments under four labels
        # the farm opens only the commitments whose sealed bit equals their own target; the rest are never opened
        opened = [c for c in committed if rng.getrandbits(1) == field.target_of(sig, c)]
        triples.append((d, len(committed), len(opened)))
        naive_n, naive_matches = naive_n + len(opened), naive_matches + len(opened)  # what dropping misses would show
    s = field.summarize(triples, SD)
    assert s["n"] == 12_000 and abs(s["difference"]) <= s["band"]                  # chance: the misses are counted
    assert naive_n and naive_matches / naive_n == 1.0              # without the miss rule the farm would look perfect


def biased_guessers(rng: random.Random, n_days: int, per_day: int, lean: float) -> list[tuple[str, int, int]]:
    """(day, n, matches) for guessers who say "1" with probability `lean`, against per-intention targets."""
    out = []
    for d in days(n_days):
        sig = sig_of(("biased", d))
        n = m = 0
        for c in commitments_of(d, per_day, rng):
            guess = 1 if rng.random() < lean else 0
            n, m = n + 1, m + (guess == field.target_of(sig, c))
        out.append((d, n, m))
    return out


def test_strongly_biased_guessers_stay_inside_the_band_at_about_the_stated_rate():
    rng = random.Random(20261125)
    trials, inside = 300, 0
    for _ in range(trials):
        s = field.summarize(biased_guessers(rng, 12, 8, 0.9), SD)              # 90% of the intentions say "1"
        inside += s["inside"]
    assert 0.92 < inside / trials < 0.985, inside / trials                       # ~95%: the band holds
    # the old shared-bit design for contrast: one bit a day, so a whole day's matches are all or nothing
    old_inside = 0
    for _ in range(trials):
        n = m = 0
        for _day in range(12):
            bit = rng.getrandbits(1)
            n, m = n + 8, m + sum((1 if rng.random() < 0.9 else 0) == bit for _ in range(8))
        old_inside += abs(m - n / 2) <= field.band(n)
    assert old_inside / trials < 0.8


def test_the_recorded_start_day_is_the_one_a_tally_before_it_never_shows():
    s = field.summarize([("2026-11-24", 50, 50), ("2026-11-25", 4, 2)], "2026-11-25")
    assert (s["n"], s["matches"]) == (4, 2)
    assert field.summarize([("2026-11-24", 50, 50)], "2026-11-25")["sentence"] == field.EMPTY


def test_many_labels_are_coins_that_move_the_line_nowhere_on_average():
    rng = random.Random(11)
    diffs = []
    for _trial in range(300):
        n = matches = 0
        for _day in range(20):
            for _label in range(5):                            # five labels, one operator, each its own target
                n += 1
                matches += rng.getrandbits(1) == rng.getrandbits(1)
        diffs.append(matches - n / 2)
    assert abs(sum(diffs) / len(diffs)) < 1.5


# ── the verifier reads a stand-in relay ───────────────────────────────────────────────────────────────

class StandIn:
    """A relay's records for seeded days as its routes serve them, with a throwaway key and a log as a list. A day's
    commitments are logged in one batch, in hash order, a minute after the cutoff; a log state is signed five minutes
    before the round; `late` ones are logged after the round, past the state."""

    def __init__(self):
        self.priv = ed25519.Ed25519PrivateKey.generate()
        self.key = self.priv.public_key().public_bytes_raw().hex()
        self.rows: dict[str, dict] = {}
        self.log: list[dict] = []
        self.states: dict[int, dict] = {}
        self.cuts: dict[str, int] = {}
        self.rng = random.Random(5)

    def _append(self, record: dict, at: float) -> None:
        self.log.append({"index": len(self.log), "record": {
            **record, "logged_at": datetime.fromtimestamp(at, UTC).isoformat()}})

    def leaves(self, size: int) -> list[bytes]:
        return [translog.leaf_hash(translog.canonical(e["record"])) for e in self.log[:size]]

    def sign_state(self, at: float) -> int:
        state = {"type": translog.STATE_TYPE, "relay_public_key": self.key, "size": len(self.log),
                 "root": translog.root(self.leaves(len(self.log))).hex(),
                 "at": datetime.fromtimestamp(at, UTC).isoformat(), "epoch": 1}
        state["signature"] = self.priv.sign(translog.state_bytes(state)).hex()
        self.states.setdefault(len(self.log), state)          # a real log signs a size once
        return len(self.log)

    def intents(self, day: str, bits: list[int], *, late: set[int] = frozenset()) -> list:
        """Seal one intention a bit; log the batch (hash order) and a state, then the `late` ones; return the openings."""
        round_t = rand.round_time(omens.day_round(day))
        made = []
        for i, b in enumerate(bits):
            n = nonce_of(self.rng)
            made.append({"token": f"u{i:02d}", "commitment": field.commitment(day, b, n), "bit": b, "nonce": n,
                         "late": i in late})
        made.sort(key=lambda m: m["commitment"])
        for m in made:
            if not m["late"]:
                self._append({"kind": "field_commitment", "day": day, "token": m["token"],
                              "commitment": m["commitment"]}, round_t - 3600 + 60)
        self.cuts[day] = self.sign_state(round_t - 300)
        for m in made:
            if m["late"]:
                self._append({"kind": "field_commitment", "day": day, "token": m["token"],
                              "commitment": m["commitment"]}, round_t + 60)
        return made

    def day(self, day: str, sig: bytes, bits: list[int], *, open_all: bool = True, skip: set[int] = frozenset(),
            omit_commitments: set[int] = frozenset(), **kw) -> dict:
        made = self.intents(day, bits, **kw)
        counted = [m for m in made if not m["late"]]
        opened = [m for i, m in enumerate(counted) if open_all and i not in skip]
        shown = [m for i, m in enumerate(counted) if i not in omit_commitments]
        body = W.signed_field_day_payload(RELAY, day, omens.day_round(day), sig.hex(), len(counted), len(opened),
                                          sum(1 for m in opened if m["bit"] == field.target_of(sig, m["commitment"])),
                                          field.FORMULA, self.cuts[day])
        row = {"day": day, "round": omens.day_round(day), "beacon_sig": sig.hex(), "relay": RELAY,
               "formula": field.FORMULA, "cut": self.cuts[day],
               "commitments": [{"token": m["token"], "commitment": m["commitment"], "log_index": 0} for m in shown],
               "openings": [{k: m[k] for k in ("token", "commitment", "bit", "nonce")} for m in opened],
               "tally": {"body": body, "signature": self.priv.sign(W.relay_bytes(body)).hex()}}
        self.rows[day] = row
        return row

    def get(self, path: str) -> dict:
        if path.startswith("/health"):
            return {"relay_id": RELAY, "relay_public_key": self.key}
        if path == "/log/state":
            return self.states[max(self.states)]
        if path.startswith("/log/state?size="):
            return self.states[int(path.split("size=")[1])]
        if path == "/field":
            return {"start_day": "2026-11-25"}
        if path.startswith("/field/days"):
            after = path.split("after=")[1].split("&")[0]
            rows = [r for d, r in sorted(self.rows.items()) if d > after]
            return {"days": rows[:10], "next": rows[9]["day"] if len(rows) > 10 else None}
        if path.startswith("/log/entries?start="):
            start = int(path.split("start=")[1].split("&")[0])
            return {"entries": self.log[start:start + int(path.split("limit=")[1])]}
        if path.startswith("/log/entries?ref="):
            c = path.split("field_commitment:")[1].split("&")[0]
            return {"entries": [e for e in self.log if e["record"].get("commitment") == c]}
        if path.startswith("/log/proof/inclusion"):
            index, size = (int(path.split(f"{k}=")[1].split("&")[0]) for k in ("index", "size"))
            return {"index": index, "size": size,
                    "proof": [h.hex() for h in translog.inclusion_proof(index, self.leaves(size))]}
        raise AssertionError(path)


def seeded(n_days: int = 6) -> tuple[StandIn, list[str]]:
    relay = StandIn()
    ds = days(n_days)
    for d in ds:
        relay.day(d, sig_of(d), [relay.rng.getrandbits(1) for _ in range(relay.rng.randrange(0, 6))])
    return relay, ds


def run(relay, ds, **kw):
    return V.verify(relay.get, bls=False, today=(date.fromisoformat(ds[-1]) + timedelta(days=1)).isoformat(), **kw)


def test_the_verifier_agrees_with_an_honest_relay_and_with_and_without_the_log_scan():
    relay, ds = seeded(30)
    for scan in (True, False):
        rep = run(relay, ds, scan=scan)
        assert rep["ok"], rep["problems"]
        assert rep["days"] == 30 and rep["unopened"] == []
        want = field.summarize([(r["day"], r["tally"]["body"]["n"], r["tally"]["body"]["matches"])
                                for r in relay.rows.values()], SD)
        assert (rep["summary"]["n"], rep["summary"]["matches"]) == (want["n"], want["matches"])
    assert any("one token is one operator" in n for n in rep["notes"])


def test_the_verifier_counts_an_unopened_commitment_as_a_miss_and_lists_it():
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    row = relay.day(ds[0], sig, [1, 0, 1, 0], skip={1})
    rep = run(relay, ds)
    assert rep["ok"], rep["problems"]                      # the relay's own tally already counts the miss
    assert len(rep["unopened"]) == 1 and row["commitments"][1]["commitment"][:12] in rep["unopened"][0]
    assert rep["summary"]["n"] == 4


def test_a_relay_that_hides_an_opening_but_claims_it_is_caught():
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    row = relay.day(ds[0], sig, [1, 1, 1])
    gone = row["openings"].pop()                           # served one fewer than its signed tally says
    rep = run(relay, ds)
    assert not rep["ok"] and any("recomputed from the log" in p for p in rep["problems"])
    left = sum(o["bit"] == field.target_of(sig, o["commitment"]) for o in row["openings"])
    assert (rep["summary"]["n"], rep["summary"]["matches"]) == (3, left) and len(rep["unopened"]) == 1 and gone


def test_a_relay_that_leaves_a_loss_out_of_its_day_is_caught_by_the_log_scan_only():
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    relay.day(ds[0], sig, [1, 0, 0], omit_commitments={1, 2}, skip={1, 2})
    row = relay.rows[ds[0]]
    shown = row["openings"][0]
    row["tally"]["body"].update(n=1, opened=1, matches=int(shown["bit"] == field.target_of(sig, shown["commitment"])))     # a tally of the one it chose to show
    body = row["tally"]["body"]
    row["tally"]["signature"] = relay.priv.sign(W.relay_bytes(body)).hex()
    assert run(relay, ds, scan=False)["ok"]                           # without the log it looks perfect
    rep = run(relay, ds, scan=True)
    assert not rep["ok"] and sum("left it out of the day" in p for p in rep["problems"]) == 2
    assert rep["summary"]["n"] == 3                                   # the two left-out ones are misses


def test_a_day_the_relay_never_tallied_still_counts_its_logged_commitments_as_misses():
    relay, ds = seeded(3)
    relay.intents("2026-11-30", [1, 0])
    rep = V.verify(relay.get, bls=False, today="2026-12-05")
    assert not rep["ok"] and any("filed no tally" in p for p in rep["problems"])
    assert rep["summary"]["n"] >= 2 and len(rep["unopened"]) == 2


def test_a_commitment_logged_after_the_round_or_past_the_cut_does_not_count_and_the_honest_relay_passes():
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    relay.day(ds[0], sig, [1, 1], late={1})                           # an honest relay that logged one too late: not served, not counted
    rep = run(relay, ds)
    assert rep["ok"], rep["problems"]
    assert rep["summary"]["n"] == 1                                   # only the one below the cut counts
    relay, ds = StandIn(), ["2026-11-25"]
    row = relay.day(ds[0], sig, [1, 1], late={1})
    late = [e for e in relay.log if e["index"] >= row["cut"]][0]["record"]
    row["commitments"].append({"token": late["token"], "commitment": late["commitment"], "log_index": row["cut"]})
    row["commitments"].sort(key=lambda c: c["commitment"])
    rep = run(relay, ds)                                              # a relay that serves a late one as counted is caught
    assert not rep["ok"] and any("at or after the cut" in p for p in rep["problems"])


def test_a_commitment_whose_log_time_goes_backward_or_a_batch_out_of_order_is_caught():
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    relay.day(ds[0], sig, [0, 1, 1])
    relay.log[1]["record"]["logged_at"] = "2001-01-01T00:00:00+00:00"          # earlier than the entry before it
    rep = run(relay, ds)
    assert not rep["ok"] and any("dated before an entry" in p and "stepped clock" in p for p in rep["problems"])
    relay, ds = StandIn(), ["2026-11-25"]
    relay.day(ds[0], sig, [0, 1, 1])
    relay.log[0], relay.log[1] = (dict(relay.log[1], index=0), dict(relay.log[0], index=1))      # not in hash order
    assert any("not one batch" in p for p in run(relay, ds)["problems"])


def test_a_state_signed_after_the_round_or_not_the_relays_is_caught():
    relay, ds = StandIn(), ["2026-11-25"]
    relay.day(ds[0], sig_of(ds[0]), [0, 1])
    st = relay.states[relay.cuts[ds[0]]]
    st["at"] = datetime.fromtimestamp(rand.round_time(omens.day_round(ds[0])) + 5, UTC).isoformat()
    assert any("log state" in p for p in run(relay, ds)["problems"])
    relay, ds = StandIn(), ["2026-11-25"]
    relay.day(ds[0], sig_of(ds[0]), [0, 1])
    relay.states[relay.cuts[ds[0]]]["signature"] = "00" * 64
    assert any("signature does not verify" in p for p in run(relay, ds)["problems"])


def test_a_forged_round_signature_opening_and_token_are_caught():
    relay, ds = seeded(1)
    relay.rows[ds[0]]["round"] += 1
    assert any("first published" in p for p in run(relay, ds)["problems"])
    relay, ds = seeded(1)
    relay.rows[ds[0]]["tally"]["signature"] = "00" * 64
    assert any("signature on the day's tally" in p for p in run(relay, ds)["problems"])
    relay, ds = StandIn(), ["2026-11-25"]
    sig = sig_of(ds[0])
    row = relay.day(ds[0], sig, [0, 1, 1])
    row["openings"][0]["bit"] = 1 - row["openings"][0]["bit"]          # an opening that is not the sealed bit
    assert any("does not match its commitment" in p for p in run(relay, ds)["problems"])
    relay, ds = StandIn(), ["2026-11-25"]
    row = relay.day(ds[0], sig_of(ds[0]), [0, 1])
    row["openings"][0]["token"] = "uXX"
    assert any("another token" in p for p in run(relay, ds)["problems"])
    relay, ds = StandIn(), ["2026-11-25"]
    row = relay.day(ds[0], sig_of(ds[0]), [0, 1])
    row["openings"].append({**row["openings"][0], "commitment": "ff" * 32})
    assert any("not a counted commitment" in p for p in run(relay, ds)["problems"])


def test_several_relays_pool_by_adding():
    a, ds = seeded(10)
    b = StandIn()
    for d in ds:
        b.day(d, sig_of(d), [b.rng.getrandbits(1) for _ in range(3)])
    ra, rb = run(a, ds), run(b, ds)
    pooled = V.summarize(ra["figures"] + rb["figures"])
    assert pooled["n"] == ra["summary"]["n"] + rb["summary"]["n"]
    assert pooled["matches"] == ra["summary"]["matches"] + rb["summary"]["matches"]


def test_the_omens_verifier_never_reads_the_fields_tables_and_the_field_never_reads_omens_tables():
    text = (ROOT / "scripts" / "verify_omens.py").read_text()
    assert "field" not in text.replace("fields", "")
    for mod in ("omens.py", "omens_db.py"):
        assert "field_" not in (ROOT / "src" / "emporia" / mod).read_text().replace("intention field", "")


def test_a_counted_commitment_must_be_in_the_log_the_relay_signed():
    """The entries are hashed by the verifier and held against the root of the signed state they are counted below:
    a state with a made-up root, or a record changed after the state was signed, is a disagreement. (Before this the
    entries were read as served, and a root of zeros passed.)"""
    relay = StandIn()
    d = "2026-11-25"
    row = relay.day(d, sig_of(d), [0, 1, 1])
    assert run(relay, [d])["ok"]
    honest = dict(relay.states[row["cut"]])
    made_up = {**honest, "root": "00" * 32}
    made_up["signature"] = relay.priv.sign(translog.state_bytes({k: v for k, v in made_up.items() if k != "signature"})).hex()
    relay.states[row["cut"]] = made_up
    rep = run(relay, [d])
    assert not rep["ok"] and sum("is not in the log the relay signed at the cut" in p for p in rep["problems"]) == 3
    relay.states[row["cut"]] = honest
    assert run(relay, [d])["ok"]
    relay.log[0]["record"]["logged_at"] = "2026-11-24T22:59:59+00:00"          # one record, changed after the signing
    rep = run(relay, [d])
    assert not rep["ok"] and any("under its signed root" in p for p in rep["problems"])
