"""The public timestamp of a field day's log state (`emporia.field_stamp`): the request, the bounded reading of a
hostile answer, and what `scripts/verify_field.py` makes of a stamp, with a stand-in authority made by the `openssl`
command (never the network). The limit is written down as a test: a relay that prepares several versions of a day
before the round and has each stamped passes on stamps alone, and is caught when somebody kept a copy."""
from __future__ import annotations

import base64
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import evidence_standin as S
import verify_field as VF

from emporia import field, field_stamp as FS, log_days

needs_openssl = pytest.mark.skipif(not S.HAVE_OPENSSL, reason="the openssl command is not installed")
URL = "https://r.example"
#: A day whose round is still ahead of the real clock: the stand-in authority stamps with the real time.
AHEAD = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
TODAY = (datetime.now(UTC) + timedelta(days=4)).date().isoformat()
DIGEST = FS.digest("relay-a", "2026-11-26", 45, "ab" * 32)


# ── the setting ───────────────────────────────────────────────────────────────────────────────────────

def test_the_setting_names_a_service_or_is_off_and_a_typo_sends_nothing():
    assert FS.service({}) == FS.DEFAULT_URL == "https://freetsa.org/tsr"
    for off in ("off", "OFF", "0", "no", "false", " off "):
        assert FS.service({FS.SETTING: off}) == ""
    assert FS.service({FS.SETTING: "https://tsa.example/tsr"}) == "https://tsa.example/tsr"
    assert FS.service({FS.SETTING: "freetsa"}) == "" and FS.service({FS.SETTING: "ftp://x"}) == ""


# ── the request ───────────────────────────────────────────────────────────────────────────────────────

def test_the_request_is_a_fixed_69_bytes_that_hold_the_digest_and_the_nonce_and_nothing_else():
    nonce = FS.new_nonce()
    req = FS.request(DIGEST, nonce)
    assert len(req) == 69 and req[:5] == bytes.fromhex("3043020101")
    assert req.replace(DIGEST, b"").replace(nonce.to_bytes(8, "big"), b"") == \
        bytes.fromhex("3043020101" "3031" "300d06096086480165030402010500" "0420" "0208" "0101ff")
    assert 0 < nonce < 1 << 63 and FS.new_nonce() != nonce
    for bad in ((b"short", nonce), (DIGEST, 0), (DIGEST, 1 << 63)):
        with pytest.raises(ValueError):
            FS.request(*bad)


def test_the_digest_binds_the_relay_the_day_the_size_and_the_root():
    base = ("relay-a", "2026-11-26", 45, "ab" * 32)
    others = (("relay-b", *base[1:]), (base[0], "2026-11-27", *base[2:]), (*base[:2], 46, base[3]), (*base[:3], "cd" * 32))
    assert len({FS.digest(*base), *(FS.digest(*o) for o in others)}) == 5
    assert FS.binding(*base) == {"type": "emporia:field-stamp:v1", "relay": "relay-a", "day": "2026-11-26", "size": 45,
                                 "root": "ab" * 32}


@needs_openssl
def test_openssl_reads_the_request_as_a_timestamp_query(tmp_path):
    q = tmp_path / "q.tsq"
    q.write_bytes(FS.request(DIGEST, 0x615C740DAA438A04))
    text = subprocess.run(["openssl", "ts", "-query", "-in", str(q), "-text"], capture_output=True, text=True,
                          check=True).stdout
    assert "Hash Algorithm: sha256" in text and "Nonce: 0x615C740DAA438A04" in text
    assert "Certificate required: yes" in text and "Policy OID: unspecified" in text


# ── reading the answer ────────────────────────────────────────────────────────────────────────────────

@needs_openssl
def test_a_granted_answer_is_read_and_held_to_the_request(tmp_path):
    sign, _ = S.authority(tmp_path / "tsa")
    nonce = FS.new_nonce()
    answer = sign(FS.request(DIGEST, nonce))
    now = time.time()
    got = FS.check(answer, DIGEST, nonce, now)
    assert got["digest"] == DIGEST.hex() and got["nonce"] == nonce and abs(got["time"] - now) < 60
    for why, args in (("another digest", (FS.digest("relay-b", "2026-11-26", 45, "ab" * 32), nonce, now)),
                      ("nonce", (DIGEST, nonce ^ 1, now)),
                      ("five minutes", (DIGEST, nonce, now + 3600))):
        with pytest.raises(FS.Unreadable, match=why):
            FS.check(answer, *args)
    token, when = FS.ask("https://tsa.example/tsr", DIGEST, nonce, now, post=lambda url, body: sign(body))
    assert FS.check(base64.b64decode(token), DIGEST, nonce, now)["time"] == when


def test_a_refusal_and_junk_are_unreadable_and_never_another_error():
    refused = bytes.fromhex("3003" "3001" "02")                           # truncated on purpose
    rejection = bytes.fromhex("3005" "3003" "020102")                     # PKIStatus 2: rejection, no token
    with pytest.raises(FS.Unreadable, match="did not grant"):
        FS.read(rejection)
    junk = [b"", b"\x30", refused, b"\x30\x84\xff\xff\xff\xff", b"\x30\x80\x00\x00", b"\x1f\x81\x01\x00",
            b"\x30\x82\xff\xff" + b"\x00" * 10, b"x" * (FS.MAX_ANSWER + 1), os.urandom(400), "text", None]
    for j in junk:
        with pytest.raises(FS.Unreadable):
            FS.read(j)


@needs_openssl
def test_a_changed_or_cut_answer_never_raises_anything_but_unreadable(tmp_path):
    sign, _ = S.authority(tmp_path / "tsa")
    nonce = FS.new_nonce()
    answer = sign(FS.request(DIGEST, nonce))
    now, refused = time.time(), 0
    for i in range(1500):
        b = bytearray(answer)
        for _ in range(1 + i % 4):
            b[int.from_bytes(os.urandom(2), "big") % len(b)] = os.urandom(1)[0]
        cut = bytes(b[:len(b) - (i % 7) * 13]) if i % 3 == 0 else bytes(b)
        try:
            FS.check(cut, DIGEST, nonce, now)
        except FS.Unreadable:
            refused += 1
    assert refused > 300                       # the rest changed bytes the relay does not read (the signature: openssl's)
    for n in range(0, len(answer), 37):
        with pytest.raises(FS.Unreadable):
            FS.read(answer[:n])


def test_a_service_that_fails_is_no_timestamp_and_no_error():
    def down(url, body):
        raise OSError("connection refused")

    def slow(url, body):
        raise TimeoutError

    for post in (down, slow, lambda url, body: b"<html>busy</html>"):
        with pytest.raises(FS.Unreadable):
            FS.ask("https://tsa.example/tsr", DIGEST, FS.new_nonce(), time.time(), post=post)


def test_what_is_sent_names_nobody():
    sent = []

    def post(url, body):
        sent.append((url, body))
        raise OSError

    with pytest.raises(FS.Unreadable):
        FS.ask("https://tsa.example/tsr", FS.digest("relay.secret-operator.example", "2026-11-26", 9, "ab" * 32),
               FS.new_nonce(), time.time(), post=post)
    (url, body), = sent
    assert url == "https://tsa.example/tsr" and len(body) == 69
    assert b"secret-operator" not in body and b"2026-11-26" not in body and FS.USER_AGENT == "emporia"


# ── the verifier ──────────────────────────────────────────────────────────────────────────────────────

def run(relay, ca, files=()):
    return VF.verify(relay.get, bls=False, today=TODAY, kept=log_days.records(files), tsa_ca=Path(ca), tsa_cert=None)


def stamped_day(tmp_path, day=AHEAD):
    sign, ca = S.authority(tmp_path / "tsa")
    relay = S.Relay()
    relay.honest_day(day)
    relay.stamp(day, sign)
    return relay, sign, ca


@needs_openssl
def test_an_honest_day_with_a_timestamp_passes_and_the_verifier_says_what_a_stamp_does_not_show(tmp_path):
    relay, _, ca = stamped_day(tmp_path)
    rep = run(relay, ca)
    assert rep["ok"], rep["problems"]
    assert "a timestamp of " in rep["outside"][0] and "which holds all 6 counted commitment(s)" in rep["outside"][0]
    assert "no outside copy" in rep["outside"][0]
    assert any("not that it was the only one" in n for n in rep["notes"])


@needs_openssl
def test_a_stamp_is_not_counted_as_checked_without_openssl_or_the_pinned_certificate(tmp_path):
    relay, _, ca = stamped_day(tmp_path)
    rep = run(relay, tmp_path / "missing.pem")
    assert rep["ok"] and "NOT CHECKED" in rep["outside"][0] and "pinned certificate" in rep["outside"][0]
    real = shutil.which
    VF.shutil.which = lambda name: None
    try:
        rep = run(relay, ca)
    finally:
        VF.shutil.which = real
    assert rep["ok"] and "NOT CHECKED: openssl is not installed here" in rep["outside"][0]


@needs_openssl
def test_a_stamp_by_another_authority_fails_the_day(tmp_path):
    relay, _, _ = stamped_day(tmp_path)
    _, other_ca = S.authority(tmp_path / "other")
    rep = run(relay, other_ca)
    assert not rep["ok"] and any("openssl does not accept" in p for p in rep["problems"])


@needs_openssl
def test_a_commitment_above_the_stamped_log_fails_the_day(tmp_path):
    sign, ca = S.authority(tmp_path / "tsa")
    relay = S.Relay()
    relay.honest_day(AHEAD, n=0)
    relay.stamp(AHEAD, sign)                                         # the log before any commitment
    made = relay.intentions(AHEAD, S.beacon_sig(AHEAD), 3, seed="later")
    relay.batch(AHEAD, made, field.closes_at(AHEAD) + 40)
    relay.sign_state(field.closes_at(AHEAD) + 41)
    relay.tally(AHEAD, S.beacon_sig(AHEAD), made, len(relay.log))
    rep = run(relay, ca)
    assert not rep["ok"] and sum("is above the stamped log" in p for p in rep["problems"]) == 3


@needs_openssl
def test_a_stamp_over_another_day_or_another_log_fails_the_day(tmp_path):
    relay, sign, ca = stamped_day(tmp_path)
    good = dict(relay.rows[AHEAD]["stamp"])
    relay.rows[AHEAD]["stamp"] = {**good, "size": good["size"] - 1}             # says a size the token is not over
    assert any("is not over this relay's log state" in p for p in run(relay, ca)["problems"])
    other = S.Relay()
    other.honest_day(AHEAD, posts=6)
    other.rows[AHEAD]["stamp"] = good                                           # another relay's stamp, borrowed
    rep = run(other, ca)
    assert not rep["ok"] and any("another log" in p or "does not serve" in p for p in rep["problems"])
    relay.rows[AHEAD]["stamp"] = {**good, "token": base64.b64encode(b"\x30\x03junk").decode()}
    assert any("cannot be read" in p for p in run(relay, ca)["problems"])


@needs_openssl
def test_a_stamp_dated_after_the_round_fails_the_day(tmp_path):
    sign, ca = S.authority(tmp_path / "tsa")
    relay = S.Relay()
    relay.honest_day(S.DAY)                                          # a day long past: the stand-in stamps it today
    relay.stamp(S.DAY, sign)
    rep = VF.verify(relay.get, bls=False, today="2026-11-28", tsa_ca=ca, tsa_cert=None)
    assert not rep["ok"] and any("dated at or after the round" in p for p in rep["problems"])


def test_a_day_whose_relay_asked_and_got_nothing_says_no_timestamp():
    relay = S.Relay()
    relay.honest_day()
    relay.rows[S.DAY]["stamp"] = {"service": "https://tsa.example/tsr", "size": 11, "root": "ab" * 32, "token": "",
                                  "note": "no timestamp: the service did not answer (ConnectError)"}
    rep = VF.verify(relay.get, bls=False, today="2026-11-28")
    assert rep["ok"] and "no timestamp (the service did not answer (ConnectError))" in rep["outside"][0]


# ── the limit: several versions, each stamped ─────────────────────────────────────────────────────────

def versions(tmp_path, n=8):
    """Before the round a relay prepares `n` versions of the day (the same log up to the batch, then a batch of its own
    making in each), and has every one stamped. After the round it keeps the version that matched best."""
    sign, ca = S.authority(tmp_path / "tsa")
    base = S.Relay()
    for i in range(5):
        base.append({"kind": "post", "post_id": f"p{i}", "is_deleted": False}, S.round_t(AHEAD) - 30_000 + i)
    base.sign_state(S.round_t(AHEAD) - 20_000)
    made_all = []
    for v in range(n):
        r = base.fork()
        made = r.intentions(AHEAD, b"", 12, seed=f"version {v}")
        r.batch(AHEAD, made, field.closes_at(AHEAD) + 30)
        r.sign_state(field.closes_at(AHEAD) + 31)
        r.stamp(AHEAD, sign)
        made_all.append((r, made))
    sig = S.beacon_sig(AHEAD)                                        # the round is published: now the relay chooses

    def score(made):
        return sum(1 for m in made if field.target_of(sig, m["commitment"]) == m["bit"])
    return base, made_all, sig, ca, score


@needs_openssl
def test_the_best_of_several_stamped_versions_passes_on_stamps_alone(tmp_path):
    """Written down as a fact: a timestamp shows a state existed before the round, not that it was the only one."""
    _, made_all, sig, ca, score = versions(tmp_path)
    best, made = max(made_all, key=lambda rm: score(rm[1]))
    assert score(made) > 6 and score(made) > min(score(m) for _, m in made_all)       # better than chance, by choice
    best.tally(AHEAD, sig, made, len(best.log))
    rep = run(best, ca)
    assert rep["ok"], rep["problems"]
    assert "which holds all 12 counted commitment(s)" in rep["outside"][0]
    assert any("not that it was the only one" in n for n in rep["notes"])               # and the output says the limit


@needs_openssl
def test_the_best_of_several_versions_is_caught_when_somebody_kept_a_copy(tmp_path):
    base, made_all, sig, ca, score = versions(tmp_path)
    shown, _ = made_all[0]                                           # what the relay served during the window
    others = made_all[1:]
    best, made = max(others, key=lambda rm: score(rm[1]))
    best.tally(AHEAD, sig, made, len(best.log))
    when = log_days.window(AHEAD)[0] + 400
    # a bridge that was served one version holds a log the chosen version is not
    one = tmp_path / "one"
    one.mkdir()
    rep = run(best, ca, [S.kept_file(one, URL, shown.copy_now(AHEAD, when))])
    assert not rep["ok"] and any("two histories of one log" in p for p in rep["problems"])
    # and a relay that showed bridges only the log before the batch has every counted commitment above their copy
    two = tmp_path / "two"
    two.mkdir()
    rep = run(best, ca, [S.kept_file(two, URL, base.copy_now(AHEAD, when))])
    assert not rep["ok"] and sum("is above an outside copy" in p for p in rep["problems"]) == 12


# ── the real service, offline ─────────────────────────────────────────────────────────────────────────

REAL = Path(__file__).parent / "fixtures" / "freetsa_answer.json"


def test_a_real_answer_of_the_default_service_is_read_and_checks_against_the_pinned_certificates():
    """One answer `https://freetsa.org/tsr` gave to this code on 2026-12-22, over a throwaway digest: the bounded reader
    and the `openssl` step are held to what the service really sends, not only to a stand-in authority's."""
    rec = json.loads(REAL.read_text())
    answer = base64.b64decode(rec["token"])
    got = FS.read(answer)
    assert got["digest"] == rec["digest"] and got["nonce"] and len(answer) < FS.MAX_ANSWER
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed here")
    says = lambda a, d: VF.openssl_says(a, d, got["time"], VF.TSA_CA, VF.TSA_CERT)[0]
    assert says(answer, rec["digest"]) is True
    assert says(answer, "00" * 32) is False
    flipped = bytearray(answer)
    flipped[-20] ^= 1
    assert says(bytes(flipped), rec["digest"]) is False


def test_an_answer_that_trickles_in_is_given_up(monkeypatch):
    """Each read is quick, so the per-read timeout never fires: the whole body has a limit of its own."""
    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass                                  # the client hung up: what this test wants

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(FS, "TOTAL_S", 0.3)
    try:
        with pytest.raises(FS.Unreadable, match="longer than"):
            FS.http_post(f"http://127.0.0.1:{server.server_address[1]}/tsr", b"q")
    finally:
        server.shutdown()
        server.server_close()


def test_the_pinned_certificates_are_in_the_repository():
    """`.gitignore` leaves every `*.pem` out, so a certificate under such a name would be here and never shipped: each
    stamp would then read NOT CHECKED everywhere else."""
    r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", str(VF.TSA_CA), str(VF.TSA_CERT)], capture_output=True, text=True)
    assert VF.TSA_CA.is_file() and VF.TSA_CERT.is_file() and not r.stdout
