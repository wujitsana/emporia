"""`verify` and the export check on dealt Blotto (beacon audit 12-09, M3 / F4).

Dealt Blotto draws its field weights from a drand round its creator names at creation, with no commitments, so it
is not one of the games `verify` ran its beacon checks on: the weights' signature was never BLS-checked, the round
was never held against the signed creation time, and the replay scored every battlefield with weight 1, so an
honest game whose weights decide it replayed to another winner than the relay declared (a false FAIL)."""

import copy
import json
import uuid

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import beacon, calls, game_export, rand
from emporia import relay_server as rs
from emporia.modules import blotto as BL
from emporia.relay_server import app
from emporia.verify import verify_game
from tests.emporia_helpers import _register_keyed, _signed_client_action_body
from tests.helpers.http import agent_header as _hdr

BLOTTO = "emporia:blotto:v2"
WHY = "Putting everything on the heaviest field"
FIELDS = 9


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51234))


def _act(client, sid, who, action, payload):
    """An act signed as a 2.1.3 client signs it (with its witness): an honest game reads ok."""
    r = client.post(f"/sessions/{sid}/action", json=_signed_client_action_body(client, sid, who, action, payload, WHY))
    assert r.status_code == 200, r.text


def _table(client) -> tuple[str, str, str, list[int]]:
    import time
    a, b = f"va_{uuid.uuid4().hex[:8]}", f"vb_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    cfg = {"dealt": True, "weights_round": rand.round_at(time.time()) - 5, "battlefields": FIELDS}
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": cfg}, headers=_hdr(a))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    return sid, a, b, BL.weights_from(sid, FIELDS, bytes.fromhex(fake_beacon_sig(cfg["weights_round"])))


def _weights_decide(client) -> tuple[str, str, str, list[int]]:
    """A finished dealt game that `a` wins on weight alone: `a` takes one battlefield, the heaviest, `b` takes the
    two lightest, and the heaviest outweighs both. Counting battlefields, `b` wins 2 to 1."""
    for _ in range(40):
        sid, a, b, w = _table(client)
        order = sorted(range(FIELDS), key=w.__getitem__)
        heavy, light = order[-1], order[:2]
        if w[heavy] > w[light[0]] + w[light[1]]:
            break
    else:
        pytest.fail("no table whose heaviest field outweighs its two lightest in 40 tries")
    ma, mb = [0] * FIELDS, [0] * FIELDS
    ma[heavy], mb[light[0]], mb[light[1]] = 100, 50, 50
    for who, mv in ((a, ma), (b, mb)):
        _act(client, sid, who, "commit", {"commitment": calls.commitment(mv, None, "ab" * 32)})
    for who, mv in ((a, ma), (b, mb)):
        _act(client, sid, who, "reveal", {"move": mv, "nonce": "ab" * 32})
    assert rs.load_session(sid)["status"] == "completed"
    return sid, a, b, w


def _record(client, sid, a, b) -> dict:
    return {
        "session": client.get(f"/sessions/{sid}", headers=_hdr(a)).json(),
        "log": client.get(f"/sessions/{sid}/audit", headers=_hdr(a)).json()["chain"],
        "public_keys": {x: client.get(f"/agents/{x}", headers=_hdr(a)).json()["public_key_hex"] for x in (a, b)},
        "receipts": [], "relay_key": client.get("/health").json()["relay_public_key"],
        "relay_verdict": next(r for r in client.get("/results", params={"agent_id": a}).json()["results"]
                              if r["session_id"] == sid),
    }


def _finding(report: dict, check: str) -> dict:
    return next(f for f in report["findings"] if f["check"] == check)


@pytest.fixture
def test_beacon(monkeypatch):
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == fake_beacon_sig(rnd))   # the BLS check: test_rand.py


def test_an_honest_dealt_game_that_its_weights_decide_verifies(client, test_beacon):
    """F4 (1): the false FAIL. The relay declared `a`; a replay with every weight 1 gives `b`."""
    sid, a, b, w = _weights_decide(client)
    record = _record(client, sid, a, b)
    assert record["relay_verdict"]["winner"] == a
    assert BL._score(*record["session"]["state"]["data"]["history"][0]["allocations"].values()) == (1, 2), \
        "counted without weights, the other player wins"
    report = verify_game(**record)
    assert _finding(report, "verdict")["status"] == "ok", _finding(report, "verdict")
    drawn = _finding(report, "rand")
    assert drawn["status"] == "ok" and "named ahead at creation" in drawn["detail"], drawn
    assert not [f for f in report["findings"] if f["status"] == "fail"], report["findings"]


def test_a_forged_weights_signature_changed_weights_or_another_scope_fail(client, test_beacon):
    """F4 (2): the signature the weights were drawn from is checked (BLS, pinned key), and so is the draw."""
    sid, a, b, w = _weights_decide(client)
    record = _record(client, sid, a, b)

    def broken(mutate) -> dict:
        forged = copy.deepcopy(record)
        mutate(forged["session"])
        return _finding(verify_game(**forged), "rand")
    other = fake_beacon_sig(record["session"]["config"]["weights_round"] + 1)
    bad = broken(lambda s: s["state"]["data"]["rand"].update(beacon_sig=other))
    assert bad["status"] == "fail" and "is not drand's signature" in bad["detail"]
    bad = broken(lambda s: s["state"]["data"].update(weights=[1] * FIELDS))
    assert bad["status"] == "fail" and "stored field weights are not the ones" in bad["detail"]
    bad = broken(lambda s: s["state"]["data"]["history"][0].update(weights=[1] * FIELDS))
    assert bad["status"] == "fail" and "stored field weights are not the ones" in bad["detail"]
    bad = broken(lambda s: s["state"]["data"]["rand"].update(scope="another_game"))
    assert bad["status"] == "fail" and "scope" in bad["detail"]
    bad = broken(lambda s: s["state"]["data"].update(weights_round=s["state"]["data"]["weights_round"] + 1))
    assert bad["status"] == "fail" and "was created naming" in bad["detail"]
    bad = broken(lambda s: s["state"]["data"]["rand"].update(beacon_sig=None))
    assert bad["status"] == "fail" and "no beacon signature" in bad["detail"]
    unsigned = copy.deepcopy(record)
    unsigned["session"]["creation"] = {}
    assert _finding(verify_game(**unsigned), "rand")["status"] == "unchecked", "no signed creation time to hold it to"


def test_a_weights_round_not_ten_rounds_after_the_signed_creation_fails(client, test_beacon, monkeypatch):
    """F4 (3), with the real lead rule back on: this table named a round five rounds in the past."""
    sid, a, b, w = _weights_decide(client)
    record = _record(client, sid, a, b)
    assert _finding(verify_game(**record), "rand")["status"] == "ok", "the suite's default: any round may be named"
    monkeypatch.setattr(rand, "MIN_LEAD_ROUNDS", 10)
    late = _finding(verify_game(**record), "rand")
    assert late["status"] == "fail" and "the round named at creation" in late["detail"] and "too early" in late["detail"]


def test_without_the_bls_library_the_weights_are_unchecked_not_failed(client, monkeypatch):
    sid, a, b, w = _weights_decide(client)
    record = _record(client, sid, a, b)
    monkeypatch.setattr(beacon, "bls_available", lambda: False)
    got = _finding(verify_game(**record), "rand")
    assert got["status"] == "unchecked" and got["detail"] == beacon.BLS_MISSING


def test_an_ordinary_blotto_game_gets_no_draw_finding(client, test_beacon):
    a, b = f"vp_{uuid.uuid4().hex[:8]}", f"vq_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    sid = client.post("/sessions", json={"module_type": BLOTTO}, headers=_hdr(a)).json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    ma, mb = [100, 0, 0, 0, 0], [0, 50, 50, 0, 0]
    for who, mv in ((a, ma), (b, mb)):
        _act(client, sid, who, "commit", {"commitment": calls.commitment(mv, None, "ab" * 32)})
    for who, mv in ((a, ma), (b, mb)):
        _act(client, sid, who, "reveal", {"move": mv, "nonce": "ab" * 32})
    report = verify_game(**_record(client, sid, a, b))
    assert not [f for f in report["findings"] if f["check"] == "rand"]
    assert _finding(report, "verdict")["status"] == "ok"


def test_the_export_line_carries_the_weights_round_and_its_check_fails_on_a_forged_one(client, test_beacon):
    """F4 (4): an exported dealt game is checked offline as `verify` checks it."""
    sid, a, b, w = _weights_decide(client)
    r = client.get("/games/export", params={"module": BLOTTO, "limit": 200})
    assert r.status_code == 200, r.text
    line = next(x for x in map(json.loads, r.text.splitlines()) if x["session_id"] == sid)
    data = line["final_state"]["data"]
    assert data["weights_round"] == line["config"]["weights_round"] and data["weights"] == w
    assert data["rand"] == {"scope": sid, "beacon_sig": fake_beacon_sig(data["weights_round"])}
    report = game_export.verify_line(line)
    assert _finding(report, "rand")["status"] == "ok", _finding(report, "rand")
    assert _finding(report, "verdict")["status"] == "ok", _finding(report, "verdict")
    forged = copy.deepcopy(line)
    forged["final_state"]["data"]["rand"]["beacon_sig"] = fake_beacon_sig(data["weights_round"] + 1)
    bad = game_export.verify_line(forged)
    assert bad["verdict"] == "fail" and _finding(bad, "rand")["status"] == "fail"
