"""The game's first name, `emporia:sluice:v1`, stays registered as a read-only alias of Spillway: a session stored
under it still displays, exports and verifies, and a new one is refused with a message naming Spillway."""
import copy
import json

from tests import test_spillway as T

from emporia import game_export
from emporia.module_sdk import MODULE_REGISTRY, get_interaction_module
from emporia.modules import spillway as S
from emporia.verify import verify_game

OLD = "emporia:sluice:v1"
client, finished = T.client, T.finished     # the fixtures, shared with the Spillway tests


def test_the_old_type_is_an_alias_of_the_same_rules_and_is_retired_for_spillway():
    old, new = MODULE_REGISTRY[OLD], MODULE_REGISTRY["emporia:spillway:v1"]
    assert issubclass(old, new) and old.RETIRED_FOR == new.MODULE_TYPE and new.RETIRED_FOR is None
    assert S.canonical_type(OLD) == new.MODULE_TYPE and S.canonical_type("emporia:chess:v1") == "emporia:chess:v1"
    assert get_interaction_module(OLD).__class__ is old


def test_creating_a_sluice_game_is_refused_naming_spillway(finished):
    c, _, agents, _ = finished
    r = c.post("/sessions", json={"module_type": OLD, "config": {}}, headers=T._hdr(agents[0]))
    assert r.status_code == 400 and r.json()["detail"] == f"{OLD} is not a game this relay offers: create emporia:spillway:v1, the same game"


def test_a_finished_game_stored_under_the_old_type_reads_exports_and_verifies(finished):
    c, sid, _, record = finished
    old = copy.deepcopy(record)
    old["session"]["module_type"] = OLD
    # the creator signed the new type into its creation, which this rename cannot re-sign: a game really made under
    # the old name carries a creation signed over it, so the stand-in drops the entry (its joins are not assessed)
    old["session"]["creation"] = {}
    report = verify_game(**old)
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] != "ok"]
    r = c.get("/games/export", params={"module": "emporia:spillway:v1", "limit": 200})
    line = next(json.loads(x) for x in r.text.splitlines() if json.loads(x)["session_id"] == sid)
    line["module"] = OLD
    line.pop("creation", None)          # as above: signed over the new type
    rep = game_export.verify_line(line)
    statuses = {f["check"]: f["status"] for f in rep["findings"]}
    # the relay's signed result names the new type, so only that check differs: this edit stands in for a game
    # that was signed under the old name
    assert statuses["replay"] == "ok" and statuses["beacons_bls"] == "ok"
    assert [f["check"] for f in rep["findings"] if f["status"] == "fail"] in ([], ["referee"]), rep["findings"]


def test_a_game_an_earlier_relay_voided_for_an_unread_round_is_unchecked_not_failed(finished, monkeypatch):
    """O9: 2.1.0 wrote that void with its own reason and no `beacon_lost`; these rules recompute `beacon_lost`. The
    `result` finding was `fail` (this assertion fails without the fix); a wrong result still fails."""
    from emporia import rand_game
    c, sid, _, _ = finished
    r = c.get("/games/export", params={"module": "emporia:spillway:v1", "limit": 200})
    line = next(json.loads(x) for x in r.text.splitlines() if json.loads(x)["session_id"] == sid)
    n = len(line["final_state"]["data"]["moves"])
    monkeypatch.setattr(S.SpillwayModule, "is_terminal",
                        lambda self, state: (True, rand_game.beacon_lost_outcome(7, moves=n)))
    line["result"] = {"winner": None, "outcome_type": "draw", "termination": "void", "moves": n,    # as 2.1.0 wrote it
                      "reason": "the beacon round could not be read, so no gate was drawn"}
    found = next(f for f in game_export.verify_line(line)["findings"] if f["check"] == "result")
    assert found["status"] == "unchecked" and "an earlier relay voided this game" in found["detail"], found
    line["result"] = {**line["result"], "winner": "someone", "outcome_type": "won", "termination": "timeout"}
    assert next(f for f in game_export.verify_line(line)["findings"] if f["check"] == "result")["status"] == "fail"
