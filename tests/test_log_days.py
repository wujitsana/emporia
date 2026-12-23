"""Copies of a relay's signed log state kept from outside it before a day's round (`emporia.log_days`): the window and
the record, the bridge's daily check keeping one (`emporia.log_witness`), and what `scripts/verify_field.py` and
`scripts/verify_omens.py` make of them: an honest day is covered, a relay that makes up its day after the round is
caught when somebody kept a copy, and a missing copy is never read as proof."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import evidence_standin as S
import verify_field as VF
import verify_omens as VO

from emporia import field, log_days, omens, rand
from emporia import log_witness as lw

DAY = S.DAY
URL = "https://r.example"
TODAY = "2026-11-28"


# ── the window and the record ─────────────────────────────────────────────────────────────────────────

def test_the_window_sits_after_the_cutoff_and_before_the_round():
    start, end = log_days.window(DAY)
    assert field.closes_at(DAY) + 300 < start < end < S.round_t(DAY) - 60
    assert log_days.round_time(DAY) == S.round_t(DAY)


def test_every_planned_moment_is_in_the_window_and_leaves_room_for_the_later_tries():
    start, end = log_days.window(DAY)
    noon = omens.day_start(DAY) - 12 * 3600
    for i in range(101):
        day, at = log_days.plan(noon, i / 100)
        assert day == DAY and start <= at <= end - (log_days.TRIES - 1) * log_days.RETRY_S
    assert len({log_days.plan(noon, i / 100)[1] for i in range(101)}) == 101          # spread, not one moment
    # a machine that starts inside the window tries in what is left of it; one that starts after it plans tomorrow's
    day, at = log_days.plan(end - 100, 0.5)
    assert day == DAY and end - 100 <= at <= end
    day, at = log_days.plan(end + 1, 0.5)
    assert day == "2026-11-27" and at >= log_days.window("2026-11-27")[0]


def state(size: int = 12, at: float | None = None) -> dict:
    relay = S.Relay()
    for i in range(size):
        relay.append({"kind": "post", "post_id": f"p{i}"}, S.round_t() - 9000 + i)
    return relay.sign_state(at if at is not None else field.closes_at(DAY) + 40)


def test_a_record_holds_the_signed_state_the_time_and_the_round_and_nothing_of_the_agent(tmp_path):
    rec = log_days.record(DAY, {**state(), "extra": "dropped"}, field.closes_at(DAY) + 900, 123)
    assert set(rec) == {"day", "state", "kept_at", "round_read"} and set(rec["state"]) == set(log_days.STATE_FIELDS)
    path = tmp_path / "plugin-data" / "emporia" / log_days.FILE
    assert log_days.add(path, URL + "/", rec)
    data = json.loads(path.read_text())
    assert data == {"v": 1, "relays": {URL: {"days": {DAY: [rec]}}}}
    assert not log_days.add(path, URL, rec)                      # the same state twice is one entry
    assert log_days.records([path]) == [{**rec, "file": str(path)}]


def test_the_file_is_append_only_and_bounded(tmp_path):
    path = tmp_path / log_days.FILE
    first = log_days.record(DAY, state(3), field.closes_at(DAY) + 700, 5)
    assert log_days.add(path, URL, first)
    for size in range(4, 4 + log_days.PER_DAY + 2):
        log_days.add(path, URL, log_days.record(DAY, state(size), field.closes_at(DAY) + 800, 5))
    held = json.loads(path.read_text())["relays"][URL]["days"][DAY]
    assert len(held) == log_days.PER_DAY and held[0] == first               # full: later ones are refused, none replaced
    one = state(2)
    for i in range(log_days.KEEP_DAYS + 5):
        day = omens.day_of(omens.day_start("2027-01-01") + i * omens.DAY_S)
        log_days.add(path, URL, log_days.record(day, one, 1.0, None))
    days = json.loads(path.read_text())["relays"][URL]["days"]
    assert len(days) == log_days.KEEP_DAYS and DAY not in days              # the oldest days go first


def test_an_unreadable_file_reads_as_empty(tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text("{not json")
    assert log_days.records([bad, tmp_path / "missing.json"]) == []
    assert log_days.add(None, URL, log_days.record(DAY, state(), 1.0, None)) is False


# ── the bridge's daily check keeps one ────────────────────────────────────────────────────────────────

class Clock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def witness(tmp_path, results, wall, *, rounds=None, days=True, rng=lambda: 0.0):
    calls = []

    def verify(relay):
        calls.append(wall.t)
        r = results[min(len(calls), len(results)) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    mono = Clock()
    path = tmp_path / "plugin-data" / "emporia" / log_days.FILE
    w = lw.Witness(URL + "/", tmp_path / "plugin-data" / "emporia" / lw.RECORD, verify=verify, clock=mono, rng=rng,
                   days=path if days else None, wall=wall,
                   read_round=rounds or (lambda: int((wall.t - rand.GENESIS) // rand.PERIOD_S) + 1))
    w.next_at = float("inf")                      # the ordinary daily check is not what these tests time
    return w, calls, path


def ok(st: dict) -> dict:
    return {"ok": True, "status": "ok", "detail": "d", "state": st, "problems": []}


def kept(path: Path) -> list[dict]:
    return log_days.records([path])


def test_the_check_runs_once_in_the_window_and_keeps_the_state_it_proved(tmp_path):
    start, end = log_days.window(DAY)
    wall = Clock(start - 5000)
    st = state()
    w, calls, path = witness(tmp_path, [ok(st)], wall)
    assert w.copy_day == DAY and start <= w.copy_at < end
    assert not w.due() and kept(path) == []
    wall.t = w.copy_at + 1
    assert w.due()
    rec = w.run()
    assert rec["status"] == "ok" and rec["notice"] is False                    # the same check, nothing new said
    got = kept(path)
    assert len(got) == 1 and got[0]["day"] == DAY and got[0]["state"] == st
    assert got[0]["round_read"] < omens.day_round(DAY) and rand.to_ts(got[0]["kept_at"]) < S.round_t()
    assert w.copy_day == "2026-11-27" and not w.due() and len(calls) == 1      # done for the day
    assert "SECRET" not in path.read_text() and set(got[0]) == {"day", "state", "kept_at", "round_read", "file"}


def test_a_state_signed_before_the_cutoff_or_a_silent_relay_is_tried_again_inside_the_window(tmp_path):
    start, end = log_days.window(DAY)
    wall = Clock(start - 5000)
    early, late = state(8, at=field.closes_at(DAY) - 500), state(12)
    w, calls, path = witness(tmp_path, [ok(early), OSError("down"), ok(late)], wall)
    wall.t = w.copy_at
    w.run()
    assert [r["state"]["size"] for r in kept(path)] == [8] and w.copy_day == DAY       # kept, and not yet enough
    assert not w.due()
    wall.t += log_days.RETRY_S
    assert w.due()
    w.run()                                                                             # the relay did not answer
    assert len(kept(path)) == 1 and w.copy_day == DAY
    wall.t += log_days.RETRY_S
    w.run()
    assert [r["state"]["size"] for r in kept(path)] == [8, 12] and w.copy_day == "2026-11-27"
    assert all(start <= t < end for t in calls)


def test_the_tries_stop_at_four_and_at_the_end_of_the_window(tmp_path):
    start, end = log_days.window(DAY)
    wall = Clock(start - 5000)
    w, calls, path = witness(tmp_path, [OSError("down")], wall)
    wall.t = w.copy_at
    for _ in range(10):
        if w.copy_day != DAY:
            break
        w.run()
        wall.t += log_days.RETRY_S
    assert len(calls) == log_days.TRIES and kept(path) == [] and all(t < end for t in calls)


def test_nothing_is_kept_once_the_round_is_out_whatever_the_local_clock_says(tmp_path):
    start, _ = log_days.window(DAY)
    wall = Clock(start - 5000)
    # the machine's clock says "inside the window", drand's newest round says the day's round is already public
    w, calls, path = witness(tmp_path, [ok(state())], wall, rounds=lambda: omens.day_round(DAY))
    wall.t = w.copy_at
    w.run()
    assert len(calls) == 1 and kept(path) == [] and w.copy_day == "2026-11-27"


def test_a_relay_with_no_log_or_a_failed_check_keeps_nothing(tmp_path):
    start, _ = log_days.window(DAY)
    for i, result in enumerate(({"ok": True, "status": "off", "detail": "no log", "state": None, "problems": []},
                                {"ok": False, "status": "fail", "detail": "the log shrank", "state": state(),
                                 "problems": ["the log shrank from 12 to 9 entries"]})):
        wall = Clock(start - 5000)
        w, calls, path = witness(tmp_path / str(i), [result], wall)
        wall.t = w.copy_at
        w.run()
        assert kept(path) == [] and not path.exists()


def test_a_machine_that_was_off_during_the_window_keeps_nothing_and_plans_the_next_day(tmp_path):
    start, end = log_days.window(DAY)
    wall = Clock(start - 5000)
    w, calls, path = witness(tmp_path, [ok(state())], wall)
    wall.t = end + 7200                                       # asleep through the whole window
    assert not w.due() and w.copy_day == "2026-11-27" and calls == [] and kept(path) == []


def test_without_a_profile_the_check_is_what_it_was(tmp_path):
    wall = Clock(log_days.window(DAY)[0] + 100)
    w, calls, path = witness(tmp_path, [ok(state())], wall, days=False)
    assert w.days is None and not w.due()                    # the window is not a reason to check
    w.next_at = 0.0
    assert w.due() and w.run()["status"] == "ok" and not path.exists()


# ── the verifiers read the copies ─────────────────────────────────────────────────────────────────────

def field_run(relay, files=()):
    return VF.verify(relay.get, bls=False, today=TODAY, kept=log_days.records(files))


def test_an_honest_day_with_a_kept_copy_passes_and_says_whose_copy_covers_it(tmp_path):
    relay = S.Relay()
    relay.honest_day()
    f = S.kept_file(tmp_path, URL, relay.copy_now(DAY, log_days.window(DAY)[0] + 400))
    rep = field_run(relay, [f])
    assert rep["ok"], rep["problems"]
    assert len(rep["outside"]) == 1 and "covers all 6 counted commitment(s)" in rep["outside"][0]
    assert str(f) in rep["outside"][0]                                        # whose copy it is: the file it came from
    assert any("held only by the relay's own operator proves nothing" in n for n in rep["notes"])


def test_a_day_with_no_copy_says_so_and_is_not_called_proven():
    relay = S.Relay()
    relay.honest_day()
    rep = field_run(relay)
    assert rep["ok"]                                                          # as before: the relay's records agree
    assert "no outside copy" in rep["outside"][0] and "no timestamp" in rep["outside"][0]
    assert any("rests on the relay's own word" in n for n in rep["notes"])


def made_up_after_the_round(relay: S.Relay, day: str = DAY, n: int = 40) -> None:
    """The relay reads the round, then builds a day in which every intention meets its target, and dates the batch
    and its log state before the round: every date in it is the relay's own."""
    sig = S.beacon_sig(day)
    made = relay.intentions(day, sig, n, match=True, seed="made up")
    relay.batch(day, made, field.closes_at(day) + 30)
    relay.sign_state(S.round_t(day) - 20)
    relay.tally(day, sig, made, len(relay.log))


def quiet_relay() -> S.Relay:
    relay = S.Relay()
    for i in range(5):
        relay.append({"kind": "post", "post_id": f"p{i}", "is_deleted": False}, S.round_t() - 30_000 + i)
    relay.sign_state(S.round_t() - 20_000)
    return relay


def test_a_relay_that_makes_up_its_day_after_the_round_passes_without_a_copy():
    """The limit of the relay's own records, written down as a fact: nothing in them shows when they were made."""
    relay = quiet_relay()
    made_up_after_the_round(relay)
    rep = field_run(relay)
    assert rep["ok"] and rep["summary"]["n"] == 40 and rep["summary"]["matches"] == 40
    assert "no outside copy" in rep["outside"][0]


def test_a_relay_that_makes_up_its_day_after_the_round_is_caught_by_a_kept_copy(tmp_path):
    relay = quiet_relay()
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)        # a bridge, before the round: five entries
    made_up_after_the_round(relay)
    rep = field_run(relay, [S.kept_file(tmp_path, URL, copy)])
    assert not rep["ok"]
    assert sum("is above an outside copy of 5 entries" in p for p in rep["problems"]) == 40
    assert "DOES NOT COVER" in rep["outside"][0]


def test_a_relay_that_rewrites_the_log_a_keeper_saw_is_caught(tmp_path):
    relay = S.Relay()
    relay.honest_day()
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    other = quiet_relay()                       # the same key, another history of the same day
    other.priv, other.key = relay.priv, relay.key
    other.states.clear()
    made_up_after_the_round(other, n=6)
    assert len(other.log) == len(relay.log)                 # the same size as the copy, another root
    rep = field_run(other, [S.kept_file(tmp_path, URL, copy)])
    assert not rep["ok"] and any("two histories of one log" in p for p in rep["problems"])


def test_a_copy_taken_before_the_batch_had_to_be_signed_fails_nothing_and_proves_nothing(tmp_path):
    relay = quiet_relay()
    early = relay.copy_now(DAY, field.closes_at(DAY) + 60)           # a minute after the cutoff: too early to judge by
    made = relay.intentions(DAY, S.beacon_sig(DAY), 4, seed="honest")
    relay.batch(DAY, made, field.closes_at(DAY) + 90)
    relay.sign_state(field.closes_at(DAY) + 91)
    relay.tally(DAY, S.beacon_sig(DAY), made, len(relay.log))
    rep = field_run(relay, [S.kept_file(tmp_path, URL, early)])
    assert rep["ok"], rep["problems"]
    assert "covers 0 of 4" in rep["outside"][0] and "have no outside copy" in rep["outside"][0]


def test_a_copy_is_only_one_when_the_relay_signed_it_and_it_was_kept_before_the_round(tmp_path):
    relay = S.Relay()
    relay.honest_day()
    good = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    after = relay.copy_now(DAY, S.round_t() + 5)                                       # kept after the round
    saw_round = relay.copy_now(DAY, log_days.window(DAY)[0] + 400, round_read=omens.day_round(DAY))
    forged = json.loads(json.dumps(good))
    forged["state"]["size"] += 1                                                       # not what the relay signed
    stranger = S.Relay()
    stranger.honest_day()
    theirs = stranger.copy_now(DAY, log_days.window(DAY)[0] + 400)                     # another relay's state
    for i, rec in enumerate((after, saw_round, forged, theirs)):
        d = tmp_path / str(i)
        d.mkdir()
        rep = field_run(relay, [S.kept_file(d, URL, rec)])
        assert rep["ok"] and "no outside copy" in rep["outside"][0], i
    assert log_days.copies_for([good], DAY, [relay.key])[0]["in_window"] is True


# ── a day on which nothing was counted ────────────────────────────────────────────────────────────────

def uncovered_day(relay: S.Relay, n: int = 4, day: str = DAY) -> None:
    """The relay logs the day's batch and stops before it signs: no signed state covers the batch before the round.
    After the round it counts nothing for the day, and says so."""
    sig = S.beacon_sig(day)
    cut = relay.latest()["size"]
    made = relay.intentions(day, sig, n, seed="honest")
    relay.batch(day, made, field.closes_at(day) + 30)
    relay.tally(day, sig, [], cut)
    relay.rows[day]["note"] = f"{n} sealed intention(s) were not covered by a signed log state before the round"
    relay.append({"kind": "post", "post_id": "later", "is_deleted": False}, S.round_t(day) + 500)
    relay.sign_state(S.round_t(day) + 501)


def test_a_day_the_relay_could_not_cover_is_told_from_a_disagreement_and_counted():
    relay = quiet_relay()
    uncovered_day(relay)
    rep = field_run(relay)
    assert rep["ok"], rep["problems"]                                         # not a disagreement for ever
    assert rep["uncovered"] == [f"{DAY}: 4 commitment(s) were logged before the round and no log state signed "
                                "before the round covers them"]
    assert rep["figures"] == [(DAY, 4, 0)] and len(rep["unopened"]) == 4      # and no match is won: they are misses


def test_a_day_with_some_commitments_counted_and_some_not_is_still_a_disagreement():
    relay = S.Relay()
    made = relay.honest_day(n=3)
    extra = relay.intentions(DAY, S.beacon_sig(DAY), 2, seed="left out")
    relay.batch(DAY, extra, field.closes_at(DAY) + 60)                        # in the log before the round, never counted
    relay.sign_state(S.round_t(DAY) + 500)
    rep = field_run(relay)
    assert not rep["ok"] and rep["uncovered"] == []
    assert sum("at or above the cut" in p and "counted as a miss" in p for p in rep["problems"]) == 2
    assert len(made) == 3


def test_a_relay_that_calls_a_day_uncovered_is_caught_by_a_copy_or_a_stamp_that_covers_it(tmp_path):
    """The excuse is closed where anything is: a signed state from before the round that does hold the batch."""
    relay = quiet_relay()
    sig = S.beacon_sig(DAY)
    cut = relay.latest()["size"]
    made = relay.intentions(DAY, sig, 4, seed="honest")
    relay.batch(DAY, made, field.closes_at(DAY) + 30)
    relay.sign_state(field.closes_at(DAY) + 31)                               # it did sign, and a bridge kept it
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    relay.tally(DAY, sig, [], cut)                                            # after the round it counts nothing
    rep = field_run(relay, [S.kept_file(tmp_path, URL, copy)])
    assert not rep["ok"] and rep["uncovered"]
    assert any("the relay counted nothing" in p and "yet an outside copy of 9 entries" in p for p in rep["problems"])
    relay.rows[DAY]["stamp"] = {"service": "https://tsa.example/tsr", "size": 9, "root": relay.latest()["root"],
                                "token": "AAAA", "time": "x"}
    rep = field_run(relay)
    assert any("yet it serves a timestamp over a log of 9 entries" in p for p in rep["problems"])


# ── omens ─────────────────────────────────────────────────────────────────────────────────────────────

def omen_day(relay: S.Relay, day: str = DAY) -> None:
    """A day an omen falls on, drawn from the relay's posts as of the latest state before the round."""
    k = 0
    while True:
        sig = hashlib.sha512(f"omen-{k}".encode()).digest()[:48]
        if VO.fall(sig):
            break
        k += 1
    posts = [(i, r) for i, r in enumerate(relay.log) if r.get("kind") == "post"]
    cut = relay.latest()["size"]
    units = sorted(({"unit": "u" + hashlib.sha256(r["post_id"].encode()).hexdigest()[:10],
                     "records": [{"ref": f"post:{r['post_id']}", "log": i}]} for i, r in posts), key=lambda u: u["unit"])
    window = {"cut": cut, "units": units}
    u = units[VO.pick(S.RELAY, "omens:v1:unit", sig, len(units))]
    ref = u["records"][VO.pick(S.RELAY, "omens:v1:record", sig, len(u["records"]))]["ref"]
    wh = hashlib.sha256(VO.canonical(window)).hexdigest()
    body = {"type": "emporia:omen:v1", "relay": S.RELAY, "day": day, "round": omens.day_round(day),
            "beacon_sig": sig.hex(), "fell": True, "cut": cut, "window_hash": wh, "ref": ref, "formula": "omens:v1"}
    relay.omen_rows[day] = {**{k: v for k, v in body.items() if k != "type"}, "window": window,
                            "signature": relay.priv.sign(VO.body_bytes(body)).hex()}


def omen_run(relay, files=()):
    return VO.verify(relay.get, bls=False, today=DAY, kept=log_days.records(files))


def test_an_omens_window_is_held_against_a_kept_copy_and_a_missing_copy_is_said(tmp_path):
    relay = quiet_relay()
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    relay.append({"kind": "post", "post_id": "late", "is_deleted": False}, S.round_t() - 100)      # an honest late post
    relay.sign_state(S.round_t() - 90)
    omen_day(relay)
    rep = omen_run(relay)
    assert rep["ok"], rep["problems"]
    assert "no outside copy" in rep["outside"][0]
    rep = omen_run(relay, [S.kept_file(tmp_path, URL, copy)])
    assert rep["ok"], rep["problems"]
    assert "5 of 6 record(s) of the window were in the log then" in rep["outside"][0]
    assert "1 entered it after the copy was taken" in rep["outside"][0]
    assert "order of the units is not pinned" in rep["outside"][0]
    assert any("could reorder them" in n for n in rep["notes"])


def test_an_omens_window_over_a_log_a_keeper_never_saw_is_caught(tmp_path):
    relay = quiet_relay()
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    other = S.Relay(relay.priv)                                    # after the round: other posts under the same key
    for i in range(5):
        other.append({"kind": "post", "post_id": f"q{i}", "is_deleted": False}, S.round_t() - 30_000 + i)
    other.sign_state(S.round_t() - 20_000)
    omen_day(other)
    rep = omen_run(other, [S.kept_file(tmp_path, URL, copy)])
    assert not rep["ok"] and any("two histories of one log" in p for p in rep["problems"])


def test_a_window_drawn_from_another_post_than_the_copy_holds_at_that_index_is_caught(tmp_path):
    """The relay rewrites one entry after the round and answers its index two ways: the new post for the window, the old one,
    with its true proof, when the copy is checked. The proof alone said "it was in the log then"."""
    import verify_omens as VO
    relay = quiet_relay()
    copy = relay.copy_now(DAY, log_days.window(DAY)[0] + 400)
    row = {"day": DAY, "window": {"units": [{"unit": "u", "records": [{"ref": "post:chosen_later", "log": 0}]}]}}
    line, bad = VO.check_copy(row, relay.get, log_days.records([S.kept_file(tmp_path, URL, copy)]), [relay.key])
    assert bad and "DOES NOT COVER" in line, line


def test_a_keepers_fast_clock_never_makes_an_early_copy_a_late_one():
    """A copy counts against a relay only when it was taken after the day's batch was due in the log. A keeper whose clock runs 25
    minutes fast took it earlier, and the drand round it had read says so: the copy is no evidence of lateness (Duet, 12-23)."""
    relay = S.Relay()
    relay.honest_day()
    said = log_days.window(DAY)[0] + 60.0
    honest = relay.copy_now(DAY, said)
    fast = relay.copy_now(DAY, said, round_read=int((said - 25 * 60 - rand.GENESIS) // rand.PERIOD_S) + 1)
    unsaid = relay.copy_now(DAY, said, round_read=None)

    def late(copy) -> bool:
        return log_days.copies_for([copy], DAY, [relay.key])[0]["in_window"]
    assert late(honest) is True and late(fast) is False and late(unsaid) is True

