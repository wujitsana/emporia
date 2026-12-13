"""The record-integrity package (2.1.3): what `verify` reads of a finished beacon game cannot be changed by the relay
without `verify` saying so.

Every test that plays a game plays it under the real round rules on the test beacon (`beacon_chain`, `tests/beacon_chain.py`):

* B-COMMIT-3, B-COMMIT-4: the commitments are the signed ones, each under its player's stable id (a renamed player's
  older game still verifies); a state whose seats differ from the signed ones is a FAIL, even when the relay recomputed
  every hand to match (the consistent forger).
* B-REPLAY-3, B-WITHHOLD-3: Liar's dice, Bargain and the auction are tied to the signed log both ways (a dropped signed
  reveal with a declared forfeit is a FAIL); stored moves with an empty log are a FAIL.
* B-VERIFY-1, B-VERIFY-2, B-VERIFY-3, B-VERIFY-5, B-VERIFY-8, B-LOST-2, B-CHAIN-4: three verdicts, no downgrade by omission,
  a checker that never raises, a script that says "the relay's word" and exits non-zero.
* B-WITHHOLD-4: a signed secret is never deleted; M5's quick win: the record is compared with what this machine kept.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from typing import Any

import pytest

from emporia import beacon_game, rand_client, rand_moves
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.verify import verify_game
from tests import beacon_chain as BC
from tests import test_beacon_contract as C
from tests import test_n1_matrix as n1
from tests.test_rand_moves import SID, T, Kept, Signs, commit_of, never, served, table

ROOT = Path(__file__).resolve().parents[1]
BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
BLOTTO = "emporia:blotto:v2"


@pytest.fixture
def relay(beacon_chain):
    return C.Relay(beacon_chain)


def _module(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]()


def _played(relay: C.Relay, module_type: str):
    """A game of `module_type` played to its end under the real rules, and its record as `verify_session` reads it."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed"
    return t, n1._record(relay.client, t.sid, t.agents)


def _fails(report: dict[str, Any]) -> list[str]:
    return [f["detail"] for f in report["findings"] if f["status"] == "fail"]


def _rand_finding(report: dict[str, Any]) -> dict[str, Any]:
    return next(f for f in report["findings"] if f["check"] == "rand")


def _keys(record: dict[str, Any]) -> dict[str, str]:
    return dict(record["public_keys"])


# ── H2: the seat a draw is computed for is the signed seat ──────────────────────────────────────────────────


@pytest.mark.parametrize("module_type", [DICE, AUCTION])
def test_a_forged_seat_in_the_states_copy_fails_even_when_the_hands_are_recomputed_to_match(relay, module_type):
    """B-COMMIT-4 (H2, the consistent forgery). After every secret is revealed the relay changes a player's seat in
    `state.data.rand.commits` until the hand it wants comes out, and stores that hand in the published result. Every
    other check passes; the commitments the players signed (`config.rand.commits`) are the only witness."""
    t, record = _played(relay, module_type)
    assert verify_game(**record)["verdict"] == "ok", "the honest game verifies"
    session = record["session"]
    data = session["state"]["data"]
    r, victim, module = data["rand"], t.agents[0], _module(module_type)
    sig, secret = bytes.fromhex(r["beacon_sig"]), bytes.fromhex(r["reveals"][victim]["s"])
    old = module.own_published(data, r["scope"], r["commits"][victim]["seat"], sig, secret)
    seat = next(k for k in range(7, 200) if module.own_published(data, r["scope"], k, sig, secret) != old)
    new = module.own_published(data, r["scope"], seat, sig, secret)
    r["commits"][victim]["seat"] = seat
    for result in (session["outcome"], record["relay_verdict"]):          # everything derived from it, consistently
        if victim in (result.get("values") or {}):
            if "value" in result:
                result["value"] += new - old
            result["values"][victim] = new
    assert module.rand_problem(data, session["participants"], session["outcome"]) == "", \
        "the forgery is consistent: the game's own recomputation from the state's copy is satisfied"
    report = verify_game(**record)
    assert report["verdict"] == "fail" and _rand_finding(report)["status"] == "fail"
    assert "not the ones its players signed" in _rand_finding(report)["detail"]


def test_a_state_with_its_commitments_taken_out_fails(relay):
    """B-COMMIT-4: leaving the state's copy out is a difference too (never a pass by omission)."""
    _, record = _played(relay, DICE)
    record["session"]["state"]["data"]["rand"].pop("commits")
    assert verify_game(**record)["verdict"] == "fail"


# ── renamed players: commitments are found by stable id ─────────────────────────────────────────────────────


def _rename(record: dict[str, Any], old: str, new: str) -> None:
    """What a rename leaves in a record: the participants and the keys and entries kept by name carry the new name; the
    commitments, the stored moves and the log keep the name each was made under (the stable id says whose they are)."""
    s = record["session"]
    s["participants"] = [new if p == old else p for p in s["participants"]]
    record["public_keys"][new] = record["public_keys"].pop(old)
    joins = (s.get("creation") or {}).get("joins") or {}
    if old in joins:
        joins[new] = joins.pop(old)
    if (s.get("creation") or {}).get("creator") == old:
        s["creation"]["creator"] = new


@pytest.mark.parametrize("module_type", [DICE, AUCTION])
def test_a_renamed_players_older_game_still_verifies(relay, module_type):
    """B-COMMIT-3: `check_record` keys each commitment by its player's stable id, so a player renamed since the game
    keeps its commitment, its reveal and its moves, and the game verifies as before."""
    t, record = _played(relay, module_type)
    _rename(record, t.agents[1], "renamed_" + t.agents[1])
    report = verify_game(**record)
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] != "ok"]
    assert report["stored_moves"]["status"] == "ok"


def test_a_commitment_no_stable_id_can_find_reads_unverified_never_fail_or_ok(relay):
    """B-COMMIT-3: a renamed player whose record gives no stable id anywhere cannot be matched to its commitment: the
    check says so ("unchecked", the record reads "unverified"), and does not fail the game for it."""
    t, record = _played(relay, DICE)
    _rename(record, t.agents[1], "renamed_" + t.agents[1])
    session = record["session"]
    for commits in (session["config"]["rand"]["commits"], session["state"]["data"]["rand"]["commits"]):
        for c in commits.values():
            c.pop("stable_id", None)
    for join in session["creation"]["joins"].values():
        join.pop("stable_id", None)
    status, why = beacon_game.check_record(_module(DICE), session, _keys(record), record["relay_verdict"], record["log"])
    assert status == beacon_game.UNCHECKED and "stable id" in why, (status, why)
    assert _rand_finding(verify_game(**record))["status"] == "unchecked", "the draws are not failed for it"


def test_a_commitment_signed_by_another_identity_than_its_players_fails(relay):
    """B-COMMIT-3: the commitment under a name must be signed under the stable id the record gives that player."""
    t, record = _played(relay, DICE)
    for copy_of in (record["session"]["config"]["rand"]["commits"], record["session"]["state"]["data"]["rand"]["commits"]):
        copy_of[t.agents[0]]["stable_id"] = "0" * 64
    status, _ = beacon_game.check_record(_module(DICE), record["session"], _keys(record), record["relay_verdict"],
                                         record["log"])
    assert status == beacon_game.FAIL


# ── H3: the stored moves are the signed ones, both directions ───────────────────────────────────────────────


@pytest.mark.parametrize("module_type", [DICE, BARGAIN, AUCTION])
def test_a_game_whose_stored_moves_are_the_signed_ones_verifies_ok_and_its_result_counts_as_checked(relay, module_type):
    """B-REPLAY-3: these three games verified as "unchecked" because nothing tied their stored moves to the log."""
    _, record = _played(relay, module_type)
    report = verify_game(**record)
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] != "ok"]
    assert report["stored_moves"]["status"] == "ok" and report["result_checked"] is True


def _forge_dice(t, record):
    """Drop a signed reveal and declare a forfeit against that player, with the published result to match."""
    session = record["session"]
    data = session["state"]["data"]
    victim, other = t.agents
    del data["rand"]["reveals"][victim]
    forfeit = {"winner": other, "outcome_type": "won", "termination": "forfeit", "refused_by": [victim],
               "values": {other: record["relay_verdict"]["values"][other]} if record["relay_verdict"].get("values")
               else {other: session["outcome"]["values"][other]}}
    session["outcome"] = {**session["outcome"], **forfeit}
    record["relay_verdict"] = {**record["relay_verdict"], **forfeit}
    session["state"]["metadata"]["clock_end"] = dict(forfeit)
    return f"reveal of {victim} is in the signed log and not in the record"


def _forge_bargain(t, record):
    """Give the other player the goods the last offer's maker kept, in the stored offer and in the result."""
    session = record["session"]
    last = session["state"]["data"]["offers"][-1]
    a, b = list(last["allocation"])
    last["allocation"] = {a: last["allocation"][b], b: last["allocation"][a]}
    if isinstance(session["outcome"].get("allocation"), dict):
        session["outcome"]["allocation"] = dict(last["allocation"])
    return f"the offer {len(session['state']['data']['offers'])} the record stores is not the one signed in the log"


def _forge_auction(t, record):
    """Change a revealed bid in the stored state."""
    data = record["session"]["state"]["data"]
    who = t.agents[0]
    data["revealed"][who] = data["revealed"][who] + 1 if data["revealed"][who] < 300 else data["revealed"][who] - 1
    return f"the bid of {who} the record stores is not the one signed in the log"


FORGERIES = {DICE: _forge_dice, BARGAIN: _forge_bargain, AUCTION: _forge_auction}


@pytest.mark.parametrize("module_type", [DICE, BARGAIN, AUCTION])
def test_stored_data_changed_consistently_with_its_result_fails_the_tie_to_the_signed_log(relay, module_type):
    """B-REPLAY-3, B-WITHHOLD-3 (H3, the consistent forgery): the relay changes what it stores (a dropped signed
    reveal and a declared forfeit; a rewritten offer; a rewritten bid) and the published result with it. Recomputing
    from the stored state alone is satisfied; the signed log is the witness."""
    t, record = _played(relay, module_type)
    assert verify_game(**record)["verdict"] == "ok"
    why = FORGERIES[module_type](t, record)
    session = record["session"]
    module = _module(module_type)
    if module_type == DICE:
        assert module.rand_problem(session["state"]["data"], session["participants"], session["outcome"]) == "", \
            "the dropped reveal and the forfeit are consistent with the stored state"
    report = verify_game(**record)
    assert report["verdict"] == "fail" and report["stored_moves"]["status"] == "fail", report["findings"]
    assert why in _fails(report), (why, _fails(report))
    assert report["result_checked"] is False, "a result computed from moves the log does not hold is not checked"


@pytest.mark.parametrize("module_type", [DICE, BARGAIN, AUCTION])
def test_a_signed_move_the_record_does_not_store_and_an_empty_log_both_fail(relay, module_type):
    """B-REPLAY-3: each signed move the log holds must be stored (drop any logged move: the stored one has no signed
    partner), and stored moves with an empty log are a FAIL, never "not assessed"."""
    _, record = _played(relay, module_type)
    module, session, log = _module(module_type), record["session"], record["log"]
    why, n = beacon_game.stored_moves(module, session, log)
    assert why == "" and n > 0
    from emporia.game_kit import leavers        # (a confirmation of the closed table is no move: its own rule, B-COMMIT-6)
    moves = [e for e in log if not e.get("genesis") and not leavers.not_a_move(e) and not leavers.is_confirm(e)]
    assert moves
    for dropped in moves:
        why, _ = beacon_game.stored_moves(module, session, [e for e in log if e is not dropped])
        assert why, f"{dropped.get('action')} by {dropped.get('sender')} was dropped from the log and nothing failed"
    why, _ = beacon_game.stored_moves(module, session, [])
    assert why
    record["log"] = []
    assert verify_game(**record)["verdict"] == "fail"
    assert beacon_game.stored_moves(module, session, None) is None, "no log at all is not assessed"


# ── three verdicts ──────────────────────────────────────────────────────────────────────────────────────────


def test_the_three_verdicts_are_told_apart_in_one_place():
    """B-VERIFY-1."""
    v = beacon_game.verdict_of
    assert v(["ok", "ok"]) == "ok" and v([]) == "ok"
    assert v(["ok", "unchecked"]) == "unverified" and v(["ok"], result_checked=False) == "unverified"
    assert v(["unchecked", "fail"]) == "fail" and v(["fail"], result_checked=False) == "fail"


def test_moves_recorded_with_no_beacon_signature_fail_where_a_game_played_nothing_reads_unchecked(relay):
    """B-VERIFY-3: "no hands were drawn" is said only of a game in which nothing was played (M1)."""
    t, record = _played(relay, DICE)
    session = record["session"]
    module = _module(DICE)
    r = session["state"]["data"]["rand"]
    r["beacon_sig"], r["beacons"] = None, {}
    status, why = beacon_game.check_record(module, session, _keys(record), record["relay_verdict"], record["log"])
    assert status == beacon_game.FAIL and "no signature" in why, (status, why)
    assert verify_game(**record)["verdict"] == "fail"
    empty = copy.deepcopy(session)
    data = empty["state"]["data"]
    data.update(bids=[], ended=None)
    data["rand"]["reveals"] = {}
    status, why = beacon_game.check_record(module, empty, _keys(record), None, [])
    assert status == beacon_game.UNCHECKED and "no hands were drawn" in why


def test_a_participant_left_out_of_a_game_with_moves_fails(relay):
    """B-VERIFY-2: dropping a participant never turns a played game into "ended before it started"."""
    t, record = _played(relay, DICE)
    record["session"]["participants"] = record["session"]["participants"][:1]
    status, _ = beacon_game.check_record(_module(DICE), record["session"], _keys(record), None, record["log"])
    assert status == beacon_game.FAIL


def test_leaving_the_signed_set_out_reads_unverified_and_never_turns_a_failure_into_ok(relay):
    """B-VERIFY-2, B-N1-4 (M1): `seen` and `seen_signature` stripped from every commitment (both copies, consistently:
    what a 2.1.2 client's game also lacks) reads "unverified", never "ok" and never "fail" for that alone; with another
    commitment also forged it is still a FAIL."""
    t, record = _played(relay, DICE)
    session = record["session"]
    for commits in (session["config"]["rand"]["commits"], session["state"]["data"]["rand"]["commits"]):
        for c in commits.values():
            c.pop("seen", None)
            c.pop("seen_signature", None)
    report = verify_game(**record)
    assert report["verdict"] == "fail", "its players signed that the game carries `seen` (B-VERIFY-11): dropping it fails"
    for j in session["creation"]["joins"].values():       # a 2.1.2 client's game signed no settings and no guards
        j.pop("settings", None)
    session["state"]["metadata"].pop("clock_rounds", None)      # ... and its relay states no due-round rule (B-DUE-1)
    report = verify_game(**record)
    assert report["verdict"] == "unverified" and not _fails(report), _fails(report)
    assert "closed set is not shown" in _rand_finding(report)["detail"]
    for commits in (session["config"]["rand"]["commits"], session["state"]["data"]["rand"]["commits"]):
        commits[t.agents[1]]["hash"] = "5a" * 32
    assert verify_game(**record)["verdict"] == "fail"


@pytest.mark.parametrize("module_type", [DICE, BLOTTO])
def test_a_beacon_lost_void_reads_unverified_for_hidden_draws_and_dealt_blotto(relay, module_type):
    """B-LOST-2 (M2, F3): a void the relay ended for a round it says it could not read is its word, never "ok",
    whether the game draws hands or (dealt Blotto) public weights."""
    t, record = _played(relay, module_type)
    lost = {"winner": None, "outcome_type": "draw", "termination": "void", "beacon_lost": 123456}
    module = _module(module_type)
    status, why = beacon_game.check_record(module, record["session"], _keys(record), {**record["relay_verdict"], **lost},
                                           record["log"])
    assert status == beacon_game.UNCHECKED and "relay's word" in why, (status, why)


def test_a_silent_tesseract_round_reads_unchecked_in_the_record_check():
    """B-VERIFY-2: the module names a round that closed with a seat that sealed nothing as the relay's word (the
    record check then reads "unchecked"); the table played end to end is `tests/test_n1_matrix.py::
    test_this_verify_of_an_unflagged_silent_seal_table_reads_unverified`."""
    tess = _module("emporia:tesseract:v1")
    data = {"seats": ["a", "b"], "move_time_limit_s": 60, "reveal_window_s": 60, "phase_started_at": "2026-12-10T00:00:00+00:00",
            "seals": {"1": {"a": {"commitment": "c", "round": 5, "at": "2026-12-10T00:00:01+00:00"}}},
            "opens": {}, "rand": {"round": 3, "reveals": {}}}
    assert "closed with a seat that sealed nothing" in tess.relay_word_problem(data, {})
    assert tess.relay_word_problem({}, {}) == "", "a record the module cannot read says nothing here"


# ── a checker that never raises ─────────────────────────────────────────────────────────────────────────────


def test_a_malformed_record_is_a_fail_with_a_reason_never_a_crash(relay):
    """B-VERIFY-5 (L3): a reveal under a name with no commitment, a commitment round that is not a number, a
    commitment with a missing key, and a state that is not a dict each give FAIL."""
    t, record = _played(relay, DICE)
    module = _module(DICE)

    def check(mutate) -> tuple[str, str]:
        session = copy.deepcopy(record["session"])
        mutate(session)
        return beacon_game.check_record(module, session, _keys(record), record["relay_verdict"], record["log"])

    def stranger(s):
        s["state"]["data"]["rand"]["reveals"]["nobody"] = {"s": "00", "nonce": "00"}

    def round_text(s):
        for commits in (s["config"]["rand"]["commits"], s["state"]["data"]["rand"]["commits"]):
            commits[t.agents[0]]["beacon_round"] = "soon"

    def missing_key(s):
        for commits in (s["config"]["rand"]["commits"], s["state"]["data"]["rand"]["commits"]):
            del commits[t.agents[0]]["at"]

    def not_a_dict(s):
        s["state"]["data"]["rand"] = ["not", "a", "dict"]

    for mutate in (stranger, round_text, missing_key, not_a_dict):
        status, why = check(mutate)
        assert status == beacon_game.FAIL and why, (mutate.__name__, status, why)
    bad = copy.deepcopy(record["session"])
    bad["config"]["rand"]["commits"][t.agents[0]]["beacon_round"] = "soon"
    assert beacon_game.named_rounds(module, bad), "the script's list of named rounds reads it without raising"


# ── the script says "the relay's word" and exits non-zero ───────────────────────────────────────────────────


def _script():
    spec = importlib.util.spec_from_file_location("emporia_verify_beacon_ri", ROOT / "scripts" / "verify_beacon.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_script_checks_the_commitment_signatures_or_says_it_takes_the_relays_word(relay, monkeypatch, capsys):
    """B-VERIFY-8 (L1): with keys tied to the stable ids the commitments carry, the script checks each signature and
    passes an honest game; when the relay serves no keys the script says so, is not a pass, and exits 3 (1 when
    anything failed)."""
    t, record = _played(relay, DICE)
    session = record["session"]
    agents = {a: relay.client.get(f"/agents/{a}", headers={"x-emporia-agent-id": t.agents[0]}).json() for a in t.agents}
    audit = {"chain": record["log"]}
    mod = _script()

    def serve(session_doc, with_keys):
        def get_json(url: str) -> dict[str, Any]:
            if url.endswith("/audit"):
                return audit
            if "/agents/" in url:
                if not with_keys:
                    raise OSError("not served")
                return agents[url.rsplit("/", 1)[1]]
            return copy.deepcopy(session_doc)
        return get_json

    def run(session_doc, with_keys=True):
        monkeypatch.setattr(mod, "get_json", serve(session_doc, with_keys))
        capsys.readouterr()
        code = mod.main([t.sid, "--relay", "http://relay.invalid", "--offline"])
        return code, capsys.readouterr().out

    code, out = run(session)
    assert code == 0 and "signatures are checked below" in out and out.rstrip().endswith("all checks hold"), out
    code, out = run(session, with_keys=False)
    assert code == 3 and "UNVERIFIED commitment signatures: not checked" in out and "relay's word" in out, out
    assert "all checks hold" not in out
    forged = copy.deepcopy(session)
    for commits in (forged["config"]["rand"]["commits"], forged["state"]["data"]["rand"]["commits"]):
        commits[t.agents[1]]["hash"] = "5a" * 32
    code, out = run(forged)
    assert code == 1 and "FAIL" in out, out


def _served_script(relay, monkeypatch, capsys, module_type=DICE):
    """(script module, a runner of it on a session document, the played table): the relay serves the honest log and the
    players' documents, the session is whatever the test passes."""
    t, record = _played(relay, module_type)
    agents = {a: relay.client.get(f"/agents/{a}", headers={"x-emporia-agent-id": t.agents[0]}).json() for a in t.agents}
    mod = _script()

    def run(session_doc):
        def get_json(url: str) -> dict[str, Any]:
            if url.endswith("/audit"):
                return {"chain": record["log"]}
            if "/agents/" in url:
                return agents[url.rsplit("/", 1)[1]]
            return copy.deepcopy(session_doc)
        monkeypatch.setattr(mod, "get_json", get_json)
        capsys.readouterr()
        code = mod.main([t.sid, "--relay", "http://relay.invalid", "--offline"])
        return code, capsys.readouterr().out
    return mod, run, t, record


def test_the_script_reads_a_changed_stored_result_as_fail_though_the_beacon_parts_hold(relay, monkeypatch, capsys):
    """B-VERIFY-2 (review note): the beacon parts of an honest record hold, the stored result names another winner than
    the signed moves give: the script runs `verify_game` and reads FAIL, saying the whole-game check decided."""
    _, run, t, record = _served_script(relay, monkeypatch, capsys)
    session = record["session"]
    code, out = run(session)
    assert code == 0 and "verify_game: the log" in out, out
    changed = copy.deepcopy(session)
    outcome = changed["outcome"]
    outcome["winner"] = next(a for a in t.agents if a != outcome.get("winner"))
    outcome["outcome_type"] = "won"
    code, out = run(changed)
    # (the first failing finding decides: the result the draws recompute, or the replay of the moves)
    assert code == 1 and "FAIL verify_game decided:" in out and ("replaying the moves gives" in out
                                                                  or "recomputing the result" in out), out
    assert "all checks hold" not in out


def test_the_script_never_reads_ok_what_verify_game_reads_unverified(relay, monkeypatch, capsys):
    """B-VERIFY-2: a record the game check reads "unverified" (here: the game declares no result, so there is nothing to
    compare the replay with) is never ok from the script, and a stubbed game check that reads "unverified" gives exit 3
    and one that reads "fail" gives exit 1; the line
    printed names the check that decided."""
    from emporia import verify
    _, run, t, record = _served_script(relay, monkeypatch, capsys)
    session = copy.deepcopy(record["session"])
    session["outcome"] = None
    assert verify_game(**{**record, "session": session, "relay_verdict": None})["verdict"] != "ok"
    code, out = run(session)
    assert code in (1, 3), out                      # never 0: check_record may itself fail a record with no result
    assert "all checks hold" not in out and "verify_game decided" in out, out
    # with the beacon parts honest, a game check that reads unverified or fail alone decides the script's verdict
    for verdict, want in (("unverified", 3), ("fail", 1)):
        status = "unchecked" if verdict == "unverified" else verdict          # a finding is ok, fail or unchecked
        report = {"verdict": verdict, "findings": [{"check": "verdict", "status": status, "detail": "stub"}]}
        monkeypatch.setattr(verify, "verify_game", lambda report=report, **kw: report)
        code, out = run(record["session"])
        assert code == want and f"{verdict.upper()} verify_game decided: verdict: stub" in out, (verdict, out)


def test_the_script_without_the_signed_log_is_unverified_not_ok(relay, monkeypatch, capsys):
    """B-VERIFY-2: the relay serves no log, so the whole-game check cannot run: the script says so and is not a pass."""
    mod, run, t, record = _served_script(relay, monkeypatch, capsys)
    monkeypatch.setattr(mod, "read_log", lambda relay_url, sid: None)
    code, out = run(record["session"])
    assert code == 3 and "served no signed log" in out and "all checks hold" not in out, out


# ── a signed secret is never deleted ────────────────────────────────────────────────────────────────────────


def test_a_join_the_relay_did_not_take_keeps_the_secret_it_signed_and_the_table_claims_it_back():
    """B-WITHHOLD-4 (M4): the answer to a join was lost (a timeout, a 502 from a relay that kept the join). The secret
    of the commitment that join signed is kept under its hash, and when the table lists that commitment it is the
    record again, so the player can reveal it."""
    kept = Kept()
    plan = rand_moves.join_plan(table(DICE, {"x": commit_of(0, "ab")}), SID, "me", T, kept, Signs(), with_commit=True)
    mine = dict(kept.rec)
    rand_moves.join_undone(plan.before, kept)
    assert kept.rec.get("s") is None and kept.rec[rand_client.SPARE][mine["hash"]]["s"] == mine["s"], "not deleted"
    listed = {"hash": mine["hash"], "seat": mine["seat"], "beacon_round": mine["beacon_round"]}
    revealed = rand_moves.move_plan({**served(DICE), "config": {"rand": {"commits": {"me": listed}}}}, "reveal", {}, T,
                                    kept, cls=_module(DICE).__class__, check=never, ended=lambda rec: "")
    assert revealed == rand_moves.Move({"s": mine["s"], "nonce": mine["nonce"]})
    assert kept.rec["hash"] == mine["hash"] and kept.rec["s"] == mine["s"]
    # a table that lists no such commitment leaves the record as it is
    other = Kept({"s": "aa" * 32, "hash": "h1"})
    assert rand_client.claim_spare(other.rec, {"hash": "h2"}) is False and other.rec == {"s": "aa" * 32, "hash": "h1"}


def test_a_failed_second_join_does_not_lose_the_first_secret():
    """B-WITHHOLD-4: the record before the attempt is back, and both secrets are kept."""
    first = {"s": "11" * 32, "nonce": "22" * 32, "hash": "h-first", "seat": 0}
    saved = {**first, "s": "33" * 32, "hash": "h-second"}
    rand_client.shelve(saved, dict(first))
    assert {k: v for k, v in saved.items() if k != rand_client.SPARE} == first
    assert saved[rand_client.SPARE]["h-second"]["s"] == "33" * 32


# ── this machine's own record of the game ───────────────────────────────────────────────────────────────────


def _table_of(me: str = "me") -> dict[str, Any]:
    commits = {"a": {"hash": "h1", "beacon_round": 5, "seat": 0}, me: {"hash": "h2", "beacon_round": 6, "seat": 1}}
    return {"session_id": SID, "module_type": DICE, "config": {"rand": {"scope": SID, "commits": commits}},
            "state": {"data": {"dice": 3, "rand": {"scope": SID, "commits": commits}}}}


def test_verify_compares_the_record_with_the_commitments_seat_and_hash_this_machine_kept():
    """B-CLIENT-6 (M5's quick win): the set pinned when the table was complete, the signed seat and the hash of this
    player's commitment are what the record must show; a record that differs is the relay's, not this machine's."""
    sess = _table_of()
    rec = {"hash": "h2", "seat": 1, "pinned": {"a": ["h1", 5]}}
    assert rand_client.local_record_problems(sess, rec, "me") == []
    swapped = copy.deepcopy(sess)
    swapped["config"]["rand"]["commits"]["a"]["hash"] = "other"
    assert any("a is not the one this machine saw" in p for p in rand_client.local_record_problems(swapped, rec, "me"))
    added = copy.deepcopy(sess)
    added["config"]["rand"]["commits"]["late"] = {"hash": "h3", "beacon_round": 7, "seat": 2}
    assert any("late" in p for p in rand_client.local_record_problems(added, rec, "me"))
    assert any("not the one this machine made" in p for p in
               rand_client.local_record_problems(sess, {**rec, "hash": "mine"}, "me"))
    reseated = copy.deepcopy(sess)
    reseated["config"]["rand"]["commits"]["me"]["seat"] = 0
    assert any("signed seat 1" in p for p in
               rand_client.local_record_problems(reseated, {**rec, "seen": "x"}, "me"))
    assert rand_client.local_record_problems(sess, {}, "me") == [], "nothing kept: nothing to compare"


def test_the_hand_this_machine_computes_is_compared_with_the_one_the_result_publishes():
    """B-CLIENT-6 (M5's quick win): the player's own dice, from its secret and the beacon, against `values[me]` in the
    result."""
    from emporia.modules import liars_dice
    sig, secret = bytes([1]) * 48, bytes([2]) * 32
    sess = _table_of()
    mine = liars_dice.draw(SID, 1, sig, secret, 3)
    sess["outcome"] = {"values": {"me": mine}}
    rec = {"hash": "h2", "seat": 1, "beacon_sig": sig.hex(), "s": secret.hex()}
    assert rand_client.local_record_problems(sess, rec, "me") == []
    sess["outcome"] = {"values": {"me": [(mine[0] % 6) + 1, *mine[1:]]}}
    assert any("hand the result publishes" in p for p in rand_client.local_record_problems(sess, rec, "me"))


# ── the rest of the rules this package closes ───────────────────────────────────────────────────────────────


def test_a_commitment_from_someone_who_did_not_play_fails(relay):
    """B-COMMIT-3: the commitments are exactly the seated players': one more entry, whoever it names, is a FAIL."""
    t, record = _played(relay, DICE)
    ghost = {**record["session"]["config"]["rand"]["commits"][t.agents[0]], "stable_id": "1" * 64}
    for commits in (record["session"]["config"]["rand"]["commits"], record["session"]["state"]["data"]["rand"]["commits"]):
        commits["extra"] = dict(ghost)
    status, why = beacon_game.check_record(_module(DICE), record["session"], _keys(record), record["relay_verdict"],
                                           record["log"])
    assert status == beacon_game.FAIL and "did not play" in why, (status, why)


def test_the_tables_round_is_the_latest_a_seated_commitment_names_and_an_unseated_one_changes_nothing(relay):
    """B-ROUND-1 (P1): the round is the latest any seated player's commitment names. A commitment kept under a name
    that did not play, naming a later round, is a FAIL (never the round), and the honest record's round is the
    latest of the seated commitments."""
    t, record = _played(relay, DICE)
    rows = record["session"]["config"]["rand"]["commits"]
    assert record["session"]["state"]["data"]["rand"]["round"] == max(c["beacon_round"] for c in rows.values())
    later = {**rows[t.agents[0]], "stable_id": "2" * 64, "beacon_round": max(c["beacon_round"] for c in rows.values()) + 50}
    for commits in (rows, record["session"]["state"]["data"]["rand"]["commits"]):
        commits["late_one"] = dict(later)
    status, why = beacon_game.check_record(_module(DICE), record["session"], _keys(record), record["relay_verdict"],
                                           record["log"])
    assert status == beacon_game.FAIL and "did not play" in why, (status, why)


def test_a_logged_move_from_a_seat_that_is_not_a_player_or_without_its_step_fails_not_unchecked(relay):
    """B-REPLAY-2 (P2): only a move whose signature was checked is replayed. An entry from someone who is not seated,
    and an entry with no step or rationale in a game with a signed creation, are FAIL, never "unchecked"."""
    t, record = _played(relay, DICE)
    from emporia.game_kit import leavers        # (the table's own entries, like a closed-table confirmation, are no moves)
    session, log, keys = record["session"], copy.deepcopy(record["log"]), _keys(record)
    moves = [e for e in log if not e.get("genesis") and not leavers.not_a_move(e) and not leavers.is_confirm(e)]
    assert beacon_game.unsigned_move(session, log, keys) == ("", "")
    ghost = {**moves[0], "sender": "not_a_player", "stable_id": "3" * 64, "step_number": len(moves)}   # (its own step)
    status, why = beacon_game.unsigned_move(session, [*log, ghost], keys)
    assert status == beacon_game.FAIL and "is not a player of this game" in why, (status, why)
    bare = {k: v for k, v in moves[0].items() if k != "step_number"}
    status, why = beacon_game.unsigned_move(session, [bare], keys)
    assert status == beacon_game.FAIL and "without the step and rationale" in why, (status, why)
    bare = {k: v for k, v in moves[0].items() if k != "rationale"}
    assert beacon_game.unsigned_move(session, [bare], keys)[0] == beacon_game.FAIL


def test_without_the_bls_library_a_recorded_game_reads_unverified_not_ok_and_not_forged(relay, monkeypatch):
    """B-CHAIN-4: a machine that cannot check a signature says so: the finding is "unchecked", the record's verdict
    "unverified" (never "ok", never "fail")."""
    from emporia import beacon
    _, record = _played(relay, DICE)
    monkeypatch.setattr(beacon, "bls_available", lambda: False)
    report = verify_game(**record)
    assert _rand_finding(report)["detail"] == beacon.BLS_MISSING
    assert _rand_finding(report)["status"] == "unchecked" and report["verdict"] == "unverified", report["findings"]


def test_no_part_of_the_code_or_the_docs_promises_a_fallback_source_of_randomness():
    """B-DRAW-3 (L4): with the round out of reach a game waits, then voids; nothing says a draw is made from the players'
    revealed secrets alone, and a private draw without the beacon is refused."""
    from emporia import rand
    docs = (ROOT / "src" / "emporia" / "rand.py").read_text() + (ROOT / "docs" / "protocol.md").read_text() + \
        (ROOT / "docs" / "architecture-v2.md").read_text()
    flat = " ".join(docs.split())
    assert "falls back to the players" not in flat and "whole source when drand is unreachable" not in flat
    assert "may use the players' revealed secrets alone" not in flat
    assert "never made from the players' revealed secrets alone" in flat
    with pytest.raises(ValueError, match="needs the beacon"):
        rand.priv("s", 0, "x", b"", b"\x01" * 32)
