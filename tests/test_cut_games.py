"""2.1.3 cut lowest unique and the dealt form of Blotto. Neither was ever played on a live relay.

* Lowest unique is gone from the registry: a 2.1.2 agent that asks for one gets the refusal any game a relay does not
  offer gets, a finished record of one is read as stored (the rules are not run here, said plainly, never a failure),
  and an operator's older `EMPORIA_GAMES` that names it still starts the relay.
* Dealt Blotto takes no new table. What a 2.1.2 relay made stays readable and verifiable: the weights, the replay and the
  beacon check are `tests/test_dealt_blotto_verify.py`'s (from a stored record: `tests/fixtures/dealt_blotto`).
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import game_export
from emporia.game_kit import offered
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules, stored_only_note
from emporia.modules.blotto import BlottoModule
from emporia.relay_server import app
from emporia.verify import UNCHECKED, verify_game

#: Under the real round rules (tests/test_beacon_rules_baseline.py): nothing here needs them off.
pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]
from tests.emporia_helpers import _register_keyed

load_bundled_modules()
CUT = "emporia:lowest-unique:v2"
BLOTTO = "emporia:blotto:v2"
FINAL = {"phase": "reveal", "guesses": {"a": 1, "b": 1, "c": 3, "d": 2}, "max_pick": 10}


def _agent(client):
    a = f"cg_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    return a


def test_lowest_unique_is_not_a_game_here_and_a_new_table_gets_the_usual_refusal():
    assert CUT not in MODULE_REGISTRY
    client = TestClient(app, client=("127.0.0.1", 51236))
    a = _agent(client)
    r = client.post("/sessions", json={"module_type": CUT, "creator_agent_id": a, "config": {}},
                    headers={"x-emporia-agent-id": a})
    assert r.status_code == 400 and r.json()["detail"] == f"{CUT} is not a game this relay offers", r.text


def test_a_finished_record_of_it_reads_as_stored_and_never_as_a_failure():
    """The honest reading: the moves' signatures and the log stay as checkable as for any record, and the rules'
    replay says it was not run here (`stored_only_note`). The verdict is unchecked, so the record is `unverified`."""
    assert "are not run here" in stored_only_note(CUT) and "as stored" in stored_only_note(CUT)
    session = {"session_id": "s1", "module_type": CUT, "participants": ["a", "b", "c", "d"], "status": "completed",
               "state": {"data": FINAL, "metadata": {}}, "creation": {}}
    out = verify_game(session=session, log=[], public_keys={}, receipts=[], relay_key=None, relay_verdict=None)
    [verdict] = [f for f in out["findings"] if f["check"] == "verdict"]
    assert verdict["status"] == UNCHECKED and "not run here" in verdict["detail"]
    assert out["verdict"] != "fail" and out["failures"] == 0
    findings: list = []
    game_export._result_findings(CUT, FINAL, {"winner": "d"}, lambda *args: findings.append(args))
    assert findings and findings[0][0] == "result" and findings[0][1] == UNCHECKED and "not run here" in findings[0][2]


def test_a_setting_written_before_that_names_it_still_starts_the_relay_and_offers_nothing():
    for raw in ("default,lowest-unique", "default,-lowest-unique", "blotto,lowest-unique"):
        env = {"EMPORIA_GAMES": raw}
        assert offered.problems(env) == [], raw
        assert "lowest-unique" not in offered.parse(env)[0], raw
    assert offered.problems({"EMPORIA_GAMES": "default,nosuchgame"}), "an unknown name is still a mistake"
    assert "lowest-unique" not in offered.universe()


def test_a_new_dealt_blotto_table_is_refused_plainly_and_an_ordinary_one_is_taken():
    # this file plays under the beacon harness, which takes a dealt config as a 2.1.2 relay did: the relay's own check here,
    # put back before the harness's own teardown (not with monkeypatch, whose undo runs after it)
    harness = BlottoModule.validate_config
    BlottoModule.validate_config = getattr(harness, "__wrapped__", harness)
    try:
        client = TestClient(app, client=("127.0.0.1", 51237))
        a = _agent(client)
        hdr = {"x-emporia-agent-id": a}
        r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"dealt": True, "weights_round": 1}}, headers=hdr)
        assert r.status_code == 400 and "dealt Blotto is not offered here" in r.text, r.text
    finally:
        BlottoModule.validate_config = harness
    ok, why = getattr(harness, "__wrapped__", harness)(BlottoModule(), {"dealt": True, "weights_round": 1})
    assert not ok and "not offered here" in why
    assert BlottoModule().validate_config({"rounds": 3, "dealt": False}) == (True, "")
    assert BlottoModule().validate_config({}) == (True, "")


def test_old_dealt_records_keep_their_weights_and_replay_in_the_module():
    """The read-only side stays: the weights drawn from the named round, and the game's own check of them."""
    from emporia.modules import blotto as BL
    sig = bytes(range(32))
    w = BL.weights_from("sess_x", 9, sig)
    assert len(w) == 9 and all(1 <= x <= BL.MAX_WEIGHT for x in w)
    state = BlottoModule().initial_state(["a", "b"], {"dealt": True, "weights_round": 7, "rand": {"scope": "sess_x"}})
    assert state.data["dealt"] is True and state.data["weights"] is None
