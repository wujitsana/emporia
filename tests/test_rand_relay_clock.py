"""The relay's own clock gates a randomness commitment (timing audit): a backdated signed `at` must not let a
commitment name a round that is already published. A late joiner of a waiting game is still welcome: the game's
round is the latest named, its own included.

Played under the real round rules on the test beacon (`tests/beacon_chain.py`): the relay's clock is the chain's,
and a table waits past its creator's round by moving that clock."""
import time
import uuid

import pytest
from conftest import make_test_commit, signed_session_body
from fastapi.testclient import TestClient

from emporia import rand, rand_client, wire
from emporia import relay_server as rs
from emporia.relay_server import app
from tests.emporia_helpers import _register_keyed

LIARS = "emporia:liars-dice:v1"

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def test_the_relay_clock_refuses_a_backdated_commitment():
    assert rand.RELAY_CLOCK_CHECK, "the real rules: the relay's own clock gates a commitment"
    now = time.time()
    cur = rand.round_at(now)
    assert rand.relay_clock_problem(cur + 10, now) == ""
    assert "relay's clock" in rand.relay_clock_problem(cur - 5, now)


def test_an_honest_2_0_1_client_still_passes_with_a_normal_delivery_delay():
    """N-1: a client names the signed time's round + CLIENT_LEAD_ROUNDS (30); the relay needs now's round + 10, so a
    request may take (30 - 10) rounds = 60 s to arrive."""
    t = 1_800_000_000.0
    c, _ = rand_client.make_commit(lambda *a: "sig", "sess_q", "me", 0, now=t)
    assert rand.commit_round_problem(c["at"], c["beacon_round"]) == ""
    for delay in (0, 2, 10, 30, 55):
        assert rand.relay_clock_problem(c["beacon_round"], t + delay) == "", delay
    assert rand.relay_clock_problem(c["beacon_round"], t + 75) != "", "held for over a minute: refused"


def test_the_routes_apply_the_relay_clock_to_create_join_and_dealt_weights(monkeypatch, beacon_chain):
    c = TestClient(app, client=("127.0.0.1", 51240))
    a, b = f"rc_{uuid.uuid4().hex[:6]}", f"rd_{uuid.uuid4().hex[:6]}"
    _register_keyed(c, a)
    _register_keyed(c, b)
    h = {"x-emporia-agent-id": a}
    monkeypatch.setattr(rand, "commit_round_problem", lambda *_: "")    # `at` backdated: only the relay's clock is left
    # create: a commitment naming a published round
    body = signed_session_body(a, {"module_type": LIARS})
    backdated = make_test_commit(wire.session_id_for(body["nonce"]), a, 0, round_offset=-5)
    r = c.post("/sessions", json={**body, "rand_commit": backdated}, headers=h)
    assert r.status_code == 400 and "relay's clock" in r.text, r.text
    # dealt Blotto: the weights round, the same way
    r = c.post("/sessions", json={"module_type": "emporia:blotto:v2",
                                  "config": {"dealt": True, "weights_round": rand.round_at(time.time()) - 5}}, headers=h)
    assert r.status_code == 400 and "weights_round" in r.text and "relay's clock" in r.text, r.text
    # join: a game that waited past its creator's round still takes a fresh, well-led commitment (the game's
    # round becomes the joiner's, still in the future), but not a backdated one
    created = c.post("/sessions", json={"module_type": LIARS}, headers=h)      # the shim names a client's round
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    first = rs.load_session(sid)["config"]["rand"]["commits"][a]["beacon_round"]
    beacon_chain.to_round(first + 2)                                          # the table waits on
    assert first < rand.round_at(time.time())
    r = c.post(f"/sessions/{sid}/join",
               json={"agent_id": b, "rand_commit": make_test_commit(sid, b, 1, round_offset=-5)},
               headers={"x-emporia-agent-id": b})
    assert r.status_code == 400 and "relay's clock" in r.text, r.text
    r = c.post(f"/sessions/{sid}/join",
               json={"agent_id": b, "rand_commit": make_test_commit(sid, b, 1, round_offset=40)},
               headers={"x-emporia-agent-id": b})
    assert r.status_code == 200, r.text
    commits = rs.load_session(sid)["config"]["rand"]["commits"]
    assert max(int(x["beacon_round"]) for x in commits.values()) > rand.round_at(time.time())   # the deal is ahead


def test_review_a_commitment_naming_a_far_future_round_is_refused_before_the_seat_is_taken():
    """A joiner naming round 10**18 got a seat and then a 500 at start, leaving the game full and waiting."""
    cl = TestClient(app, client=("127.0.0.1", 51241))
    a, b = f"rf_{uuid.uuid4().hex[:6]}", f"rg_{uuid.uuid4().hex[:6]}"
    _register_keyed(cl, a)
    _register_keyed(cl, b)
    created = cl.post("/sessions", json={"module_type": LIARS}, headers={"x-emporia-agent-id": a})   # the test shim's commit
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    now = time.time()
    cur = rand.round_at(now)
    assert rand.MAX_LEAD_ROUNDS >= 10 * rand.CLIENT_LEAD_ROUNDS            # honest clients are well inside the cap
    assert rand.relay_clock_problem(cur + rand.CLIENT_LEAD_ROUNDS, now) == ""
    assert rand.relay_clock_problem(cur + rand.MAX_LEAD_ROUNDS + 5, now) != ""
    assert rand.relay_clock_problem(10 ** 18, now) != ""
    c, _ = rand_client.make_commit(lambda *a: "sig", "sess_q", "me", 0, now=now)
    assert rand.commit_round_problem(c["at"], c["beacon_round"]) == ""
    assert "too far ahead" in rand.commit_round_problem(c["at"], 10 ** 18)
    assert rand.commit_round_problem(c["at"], rand.round_at(rand.to_ts(c["at"])) + rand.MAX_LEAD_ROUNDS) == ""
    r = cl.post(f"/sessions/{sid}/join",
                json={"agent_id": b, "rand_commit": make_test_commit(sid, b, 1, round_offset=10 ** 18)},
                headers={"x-emporia-agent-id": b})
    assert r.status_code == 400 and "too far ahead" in r.text, r.text
    assert b not in rs.load_session(sid)["participants"]
