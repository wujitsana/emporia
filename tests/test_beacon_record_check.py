"""`verify`, the export check and `scripts/verify_beacon.py` read one record check (`emporia.beacon_game.check_record`).

(a) `test_verify_the_export_check_and_the_script_agree_on_every_case`: each beacon game is played to its end on the
    test beacon (`tests/beacon_chain.py`, the contract test's driver). Its finished record passes all three, and each
    forgery of the contract test's item 7 (`tests/test_beacon_contract.py::_forge`: a signature, a round out of its
    window, a changed draw, a swapped commitment) fails all three for the same reason. The record is the one
    `verify_session` reads: the hands a game published are in the session's `outcome` (the `/results` row has none).
(b) `test_the_recorded_results_are_the_ones_the_base_gave`: on records kept in `tests/fixtures/beacon_record_check/`,
    the findings of `verify` and of the export check are word for word the ones the code before the shared check gave
    (f82fe0d1), and the script prints every line it printed then (a forgery only the shared check finds is one more
    FAIL line, counted in its last line). To record:
      1. on this tree: EMPORIA_RECORD_BEACON_RECORD_CHECK=inputs pytest tests/test_beacon_record_check.py -k agree
         (writes inputs.json: each game's honest record and export line, and what each forgery changes in them);
      2. in a detached worktree at f82fe0d1 with this file and inputs.json copied in:
         EMPORIA_RECORD_BEACON_RECORD_CHECK=outputs pytest tests/test_beacon_record_check.py -k recorded
         (writes at_f82fe0d1.json; this file imports there, the rest skips); copy that file back.
(c) the shared pieces on plain inputs: a turn's window from the declared `Turn` (a log of moves, or of sealed sets),
    `drand_signed`, and the published results the draws are compared with.
"""

from __future__ import annotations

import ast
import copy
import functools
import importlib.util
import json
import os
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emporia import beacon, rand, rand_game

try:
    from emporia import beacon_game
except ImportError:      # the commit the results are recorded at: only the recorder runs there
    beacon_game = None
try:
    from tests import beacon_chain as BC
    from tests import test_beacon_contract as C
    from tests import test_n1_matrix as n1
except ImportError:      # the same: no test beacon there
    BC = C = n1 = None

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures") / "beacon_record_check"
INPUTS = FIXTURES / "inputs.json"
OUTPUTS = FIXTURES / "at_f82fe0d1.json"
RECORD = os.environ.get("EMPORIA_RECORD_BEACON_RECORD_CHECK", "")
TO_RECORD = ("the records are kept in tests/fixtures/beacon_record_check/ and recorded as this file's docstring says "
             "(inputs on this tree, the results at f82fe0d1)")

BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, TESSERACT, BLOTTO = "emporia:spillway:v1", "emporia:tesseract:v1", "emporia:blotto:v2"
#: the six games that draw from the beacon (the contract test's list, written out: this file imports at the base too)
GAMES = (BARGAIN, DICE, AUCTION, SPILLWAY, TESSERACT, BLOTTO)
#: the games whose draws are hands: nothing drawn is stored, the result publishes them (`values`)
HANDS = (BARGAIN, DICE, AUCTION)
CASES = ("true", "signature", "window", "draw", "commitment")
#: (case, game) -> what the script cannot see. It reads no keys: a relay serves the players' signing keys only to a
#: signed-in caller, so it does not check a commitment's signature.
SCRIPT_CANNOT = {
    ("commitment", SPILLWAY): "Spillway reveals no secret, so a changed commitment shows only in its signature",
}

#: What `_forge` changes in a record (`n1._record`) and in an exported line: kept per case as these subtrees.
PATHS = (("record", "session", "config"), ("record", "session", "state", "data"), ("record", "session", "outcome"),
         ("record", "relay_verdict"), ("line", "config"), ("line", "final_state", "data"), ("line", "result"),
         ("line", "rand"))

needs_chain = pytest.mark.skipif(C is None or beacon_game is None, reason="the test beacon is not in this checkout")
needs_check = pytest.mark.skipif(beacon_game is None, reason="emporia.beacon_game is not in this checkout")


# ── shared helpers ──────────────────────────────────────────────────────────────────────────────────────────


@functools.cache
def _script():
    spec = importlib.util.spec_from_file_location("emporia_verify_beacon_rc", ROOT / "scripts" / "verify_beacon.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_script(monkeypatch, capsys, served: dict[str, Any]) -> tuple[int, str]:
    """`scripts/verify_beacon.py SESSION --relay ... --offline` on the session as the relay serves it."""
    mod = _script()
    capsys.readouterr()
    monkeypatch.setattr(mod, "get_json", lambda url: copy.deepcopy(served))
    code = mod.main([served["session_id"], "--relay", "http://relay.invalid", "--offline"])
    return code, capsys.readouterr().out


def _findings(report: dict[str, Any]) -> list[list[str]]:
    return [[f["check"], f["status"], f["detail"]] for f in report["findings"]]


def _rand(report: dict[str, Any]) -> dict[str, Any]:
    return next(f for f in report["findings"] if f["check"] == "rand")


def _get(tree: Any, path: tuple[str, ...]) -> Any:
    for k in path:
        tree = tree.get(k) if isinstance(tree, dict) else None
    return tree


def _put(tree: dict[str, Any], path: tuple[str, ...] | list[str], value: Any) -> None:
    for k in path[:-1]:
        tree = tree.setdefault(k, {})
    tree[path[-1]] = value


# ── (a) all three agree, on the record `verify_session` reads ───────────────────────────────────────────────


def _mirror(record: dict[str, Any]) -> None:
    """The forger changes the state's copy of the commitments to match the settings' (B-COMMIT-4 fails a state that
    differs, before any check a case is about), so the check each case is about is the one reached."""
    session = record["session"]
    state_rand = (session.get("state") or {}).get("data", {}).get("rand")
    if isinstance(state_rand, dict) and state_rand.get("commits"):
        state_rand["commits"] = copy.deepcopy((session["config"].get("rand") or {}).get("commits") or {})


def _forged(case: str, t: Any, record: dict[str, Any], line: dict[str, Any]) -> tuple[dict, dict]:
    """Copies of the record and the exported line with the forgery `case` (none for "true"), as item 7 makes it: the
    record's commitments are the settings', its hands the session's `outcome`; the line's are its `rand` block."""
    record, line = copy.deepcopy(record), copy.deepcopy(line)
    if case == "true":
        return record, line
    session = record["session"]
    C._forge(case, t, t.sid, (session["config"].get("rand") or {}).get("commits") or {}, session["config"],
             session["state"]["data"], session.get("outcome") or {})
    _mirror(record)
    data = line["final_state"]["data"]
    C._forge(case, t, t.sid, (data.get("rand") or {}).get("commits") or {}, line["config"], data, line["result"])
    if line.get("rand") is not None:
        line["rand"] = copy.deepcopy(data.get("rand"))
    return record, line


def _kept(module_type: str, case: str, honest: dict[str, Any], record: dict, line: dict) -> list[list[Any]]:
    """What the forgery changed, for the inputs file. The code before the shared check read a game's hands only in
    the verdict, so a forged hand is also put there (as item 7 did then): both codes then see it."""
    forged = {"record": copy.deepcopy(record), "line": line}
    if case == "draw" and module_type in HANDS:
        forged["record"]["relay_verdict"] = {**forged["record"]["relay_verdict"],
                                             "values": copy.deepcopy(record["session"]["outcome"]["values"])}
    return [[list(p), _get(forged, p)] for p in PATHS if _get(forged, p) != _get(honest, p)]


def _store_inputs(module_type: str, entry: dict[str, Any]) -> None:
    kept = json.loads(INPUTS.read_text()) if INPUTS.exists() else {}
    kept.setdefault("games", {})[module_type] = entry
    FIXTURES.mkdir(parents=True, exist_ok=True)
    INPUTS.write_text(json.dumps(kept, sort_keys=True, separators=(",", ":")) + "\n")


@needs_chain
@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", GAMES)
def test_verify_the_export_check_and_the_script_agree_on_every_case(module_type, beacon_chain, monkeypatch, capsys):
    from emporia.game_export import verify_line
    from emporia.verify import verify_game
    relay = C.Relay(beacon_chain)
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed"
    record = n1._record(relay.client, t.sid, t.agents)
    line = n1._exported_line(relay.client, module_type, t.sid)
    assert line is not None, "the finished public game is not in /games/export"
    assert isinstance(record["session"].get("outcome"), dict), "the finished session serves no outcome"
    relay_key = line["referee"]["relay_public_key"]
    honest = {"record": record, "line": line}
    entry: dict[str, Any] = {"chain_key": rand.PUBLIC_KEY, "now": beacon_chain.true(), "relay_key": relay_key,
                             "record": record, "line": line, "cases": {}}
    for case in CASES:
        if C.CANNOT.get((7, case), {}).get(module_type):
            continue
        rec, ln = _forged(case, t, record, line)
        report = verify_game(**copy.deepcopy(rec))
        checked = verify_line(copy.deepcopy(ln), relay_key)
        code, out = _run_script(monkeypatch, capsys, rec["session"])
        entry["cases"][case] = _kept(module_type, case, honest, rec, ln)
        if case == "true":
            assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] == "fail"]
            assert checked["verdict"] == "ok", [f for f in checked["findings"] if f["status"] == "fail"]
            assert _rand(report)["status"] == "ok" and _rand(checked)["status"] == "ok"
            # the script reads no keys here (a relay serves them only to a signed-in caller): the commitments are the
            # relay's word, which it says, and exits 3 (B-VERIFY-8); every other check holds
            assert code == 3 and ("UNVERIFIED commitment signatures: not checked" in out      # (a round named at
                                  or "UNVERIFIED player keys: not tied" in out) and "  FAIL" not in out, out   # creation)
            continue
        mine, theirs = _rand(report), _rand(checked)
        assert report["verdict"] == "fail" and mine["status"] == "fail", f"verify passes a forged {case}: {mine}"
        assert checked["verdict"] == "fail" and theirs["status"] == "fail", \
            f"the export check passes a forged {case}: {theirs}"
        assert mine["detail"] == theirs["detail"], f"{case}: verify and the export check give different reasons"
        if case == "window":
            assert "too early" in mine["detail"], mine
        if (case, module_type) in SCRIPT_CANNOT:
            continue
        assert code == 1, f"the script passes a forged {case}:\n{out}"
        if case == "commitment":          # with no keys: the secret revealed against it, or the closed-table rule, shows it
            assert ("'s reveal: " in out or "signed a different set of earlier commitments" in out
                    or "closed-table rule over a set or a round that is not the one" in out), out
        else:
            assert f"  FAIL {mine['detail']}\n" in out, f"the script does not give verify's reason:\n{out}"
    if RECORD == "inputs":
        _store_inputs(module_type, entry)


# ── (b) the results are the ones recorded before the shared check ───────────────────────────────────────────


@functools.cache
def _inputs() -> dict[str, Any]:
    return json.loads(INPUTS.read_text())


def _source_value(name: str) -> Any:
    """A round rule as `src/emporia/rand.py` writes it (the suite's legacy mode changes some in place)."""
    tree = ast.parse((ROOT / "src" / "emporia" / "rand.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == name for x in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"rand.py has no {name}")


_VERIFIED: dict[tuple[str, int, str], bool] = {}


def _rules_of(monkeypatch, game: dict[str, Any]) -> None:
    """The real round rules, the chain's key the record was signed under, and the game clock at its end. One pairing
    check costs 0.2 s, so each answer is kept (by key, round and signature)."""
    for name in ("MIN_LEAD_ROUNDS", "MAX_LEAD_ROUNDS", "MIN_TURN_LEAD_ROUNDS", "MAX_TURN_LEAD_ROUNDS"):
        monkeypatch.setattr(rand, name, _source_value(name))
    monkeypatch.setattr(rand, "PUBLIC_KEY", game["chain_key"])
    real = beacon.verify

    def kept(round_no, sig_hex):
        key = (rand.PUBLIC_KEY, round_no, sig_hex)
        if key not in _VERIFIED:
            _VERIFIED[key] = real(round_no, sig_hex)
        return _VERIFIED[key]
    monkeypatch.setattr(beacon, "verify", kept)
    monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(game["now"], UTC))


def _case_of(game: dict[str, Any], case: str) -> dict[str, Any]:
    tree = copy.deepcopy({"record": game["record"], "line": game["line"]})
    for path, value in game["cases"][case]:
        _put(tree, path, copy.deepcopy(value))
    _mirror(tree["record"])
    return tree


def _summary(lines: list[str]) -> int | None:
    """The failures the script's last line counts; None when it ended before its summary."""
    last = lines[-1] if lines else ""
    if last == "all checks hold" or last.endswith("UNVERIFIED, not shown to hold"):
        return 0
    if " check(s) failed" in last:
        return int(last.split()[0])
    return None


def _script_keeps(got: dict[str, Any], want: dict[str, Any]) -> None:
    """The script prints every line it printed at the base, in order; what it adds is FAIL lines (the record check),
    which its last line counts (and, after an unverified summary, the line that says nothing was found wrong)."""
    if got["out"][-1:] == [_script().NOTHING_WRONG] and got["code"] == 3:
        got = {**got, "out": got["out"][:-1]}
    if want["code"] == 2 and not any(x.startswith("game ") for x in want["out"]):
        return          # the base read no draw here (a round named at creation): there is nothing to keep
    if _summary(want["out"]) is None:
        assert got == want
        return
    lines, before = got["out"][:-1], want["out"][:-1]
    # the one line the base printed that may go: an "ok" for a commitment the script now finds forged itself (the
    # forger mirrors the settings' copy since B-COMMIT-4, so the script reads the forgery the base never saw); its
    # FAIL line about the same commitment takes its place. A FAIL turning into ok is never accepted.
    failed_now = {x.split("'s commitment", 1)[0][len("  FAIL "):] for x in lines
                  if x.startswith("  FAIL ") and "'s commitment" in x}
    before = [x for x in before if not (x.startswith("  ok   ") and "'s commitment" in x
                                        and x.split("'s commitment", 1)[0][len("  ok   "):] in failed_now)]
    it = iter(lines)
    assert all(any(x == y for y in it) for x in before), f"a line the base printed is gone:\n{got['out']}\n{want['out']}"
    added = list((Counter(lines) - Counter(before)).elements())
    new = [x for x in added if x.startswith(("  UNVERIFIED ", "  ok   ", "  the commitments' signatures", _NOT_PROVEN))]
    added = [x for x in added if x not in new]          # what is new since the base: the verdict "unverified" lines
    assert all(x.startswith("  FAIL ") for x in added), added
    failed = _summary(want["out"]) + len(added)
    unverified = bool(new) and want["code"] == 0
    assert _summary(got["out"]) == failed and got["code"] == (1 if failed else 3 if unverified else want["code"]), got


#: What a record kept before 2.1.3 lacks: the closed-table confirmation (B-COMMIT-6) and the acts' witnesses
#: (B-WITNESS-1). Its rand finding reads "unverified" now where the base said ok; nothing else about the record changed.
_CONFIRMATION = "owed a confirmation of the closed table"
_NO_WITNESS = "carry no witness (a client before 2.1.3)"
_SINCE_BASE = (_CONFIRMATION, _NO_WITNESS)
#: The script's indented line under an "unverified" line, saying what is not proven (new since the base).
_NOT_PROVEN = "       not proven: "


def _without_confirmation(got: dict[str, Any], want: dict[str, Any]) -> dict[str, Any]:
    """`got` with the one difference B-COMMIT-6 makes in a record kept without confirmations put back to the base's
    words: a finding that was ok and is unchecked only for the missing confirmation, the script's line for it and its
    summary. A finding that is anything else (a fail, another reason to be unchecked) is left as it is."""
    def findings(now: list[list[str]], then: list[list[str]]) -> list[list[str]]:
        return [w if (g[0] == w[0] and w[1] == "ok" and g[1] == "unchecked" and any(x in g[2] for x in _SINCE_BASE))
                else g for g, w in zip(now, then, strict=False)] + now[len(then):]
    out = {**got, "verify": findings(got["verify"], want["verify"]), "export": findings(got["export"], want["export"])}
    lines = list(got["script"]["out"])
    base_ok = next((x for x in want["script"]["out"] if x.startswith("  ok   commitments are the players' own")), None)
    at = next((i for i, x in enumerate(lines) if x.startswith("  UNVERIFIED ") and any(y in x for y in _SINCE_BASE)), None)
    if base_ok is not None and at is not None and want["script"]["code"] == 0:
        lines[at] = base_ok
        if at + 1 < len(lines) and lines[at + 1].startswith(_NOT_PROVEN):
            del lines[at + 1]
        script = {**got["script"], "out": lines}
        if not any(x.startswith("  UNVERIFIED ") for x in lines):      # nothing else is unverified: the base's summary
            script = {"code": 0, "out": lines[:-1] + [want["script"]["out"][-1]]}
        out["script"] = script
    return out


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("module_type", GAMES)
def test_the_recorded_results_are_the_ones_the_base_gave(module_type, case, monkeypatch, capsys):
    from emporia.game_export import verify_line
    from emporia.verify import verify_game
    if RECORD == "inputs":
        pytest.skip("recording the inputs")
    assert INPUTS.exists(), TO_RECORD
    game = _inputs()["games"][module_type]
    if case not in game["cases"]:
        pytest.skip("the game cannot reach this case (tests/test_beacon_contract.py, CANNOT)")
    _rules_of(monkeypatch, game)
    tree = _case_of(game, case)
    code, out = _run_script(monkeypatch, capsys, tree["record"]["session"])
    got = {"verify": _findings(verify_game(**copy.deepcopy(tree["record"]))),
           "export": _findings(verify_line(copy.deepcopy(tree["line"]), game["relay_key"])),
           "script": {"code": code, "out": out.splitlines()}}
    if RECORD == "outputs":
        kept = json.loads(OUTPUTS.read_text()) if OUTPUTS.exists() else {}
        kept.setdefault(module_type, {})[case] = got
        OUTPUTS.write_text(json.dumps(kept, sort_keys=True, indent=1) + "\n")
        return
    assert OUTPUTS.exists(), TO_RECORD
    want = json.loads(OUTPUTS.read_text())[module_type][case]
    got = _without_confirmation(got, want)
    if case in ("window", "commitment") and any(f[0] == "rand" and f[1] == "fail" for f in got["verify"]):
        # the base's forger changed one copy of the commitments, so the replay drew from the other and failed too; the
        # forger mirrors both now (B-COMMIT-4), the signed moves do give the stored board, and the forged commitment
        # still fails the record (the rand finding, unchanged). Only that replay line may differ, fail to ok.
        replay_ok = ["replay", "ok"]
        want = {**want, "verify": [g if (w[:2] == ["replay", "fail"] and g[:2] == replay_ok) else w
                                   for w, g in zip(want["verify"], got["verify"], strict=False)] + want["verify"][len(got["verify"]):]}
    if case != "true":
        # a forged record may fail one more check now (2.1.3 replays the moves against the forged draw too); every
        # finding the base gave is still there, word for word, and what is added is a failure
        extra = [g for g in got["verify"] if g not in want["verify"]]
        assert all(g[1] == "fail" for g in extra), extra
        # a draw changed in the record also changes the board the moves give (dealt Blotto's weights): the replay compares the
        # two since 12-22, so its "ok" for the result alone is a failure now. Only that one finding may go, and only so
        if any(g[0] == "verdict" for g in extra):
            want = {**want, "verify": [w for w in want["verify"] if w[:2] != ["verdict", "ok"]]}
        got = {**got, "verify": [g for g in got["verify"] if g not in extra]}
    assert got["verify"] == want["verify"]
    # the forger changes the line's rand block, not the copy in its settings: the line's check of the two (the twin of
    # B-COMMIT-4) adds its FAIL; nothing else may differ, and the forged line still fails what it failed at the base
    twin = ["rand_block", "fail", "the commitments in the line's settings are not the ones in its rand block"]
    if case in ("window", "commitment"):
        got = {**got, "export": [f for f in got["export"] if f != twin]}
    if case != "true":          # as for verify above: a forged line may fail one more check, never fewer
        extra = [g for g in got["export"] if g not in want["export"]]
        assert all(g[1] == "fail" for g in extra), extra
        got = {**got, "export": [g for g in got["export"] if g not in extra]}
        if any(g[0] == "verdict" for g in extra):
            want = {**want, "export": [w for w in want["export"] if w[:2] != ["verdict", "ok"]]}
    assert got["export"] == want["export"]
    _script_keeps(got["script"], want["script"])


# ── (c) the shared pieces ───────────────────────────────────────────────────────────────────────────────────


def _module(module_type: str) -> Any:
    from emporia.module_sdk import get_interaction_module
    return get_interaction_module(module_type)


def _at(round_no: int) -> str:
    return datetime.fromtimestamp(rand.round_time(round_no), UTC).isoformat()


@needs_check
@pytest.mark.real_beacon
def test_a_turns_round_outside_its_window_is_found_from_the_declared_turn():
    near, far = 30_000_000, 30_000_000 + 1000
    moves = [{"n": 1, "by": "a", "round": near + 5, "at": _at(near)}, {"n": 2, "by": "b", "round": far, "at": _at(near)}]
    why = beacon_game.turn_window_problem(_module(SPILLWAY), {"moves": moves})
    assert why.startswith(f"move 2's round {far} is outside the window of its time: "), why
    assert beacon_game.turn_window_problem(_module(SPILLWAY), {"moves": moves[:1]}) == ""
    seals = {"1": {"a": {"round": near + 5, "at": _at(near)}}, "2": {"b": {"round": far, "at": _at(near + 6)}}}
    why = beacon_game.turn_window_problem(_module(TESSERACT), {"seals": seals})
    assert why.startswith(f"round 2: b's seal round {far} is outside the window of its time: "), why
    early = {"1": {"a": {"round": near, "at": _at(near)}}}      # a round already published when the seal was made
    assert "too early" in beacon_game.turn_window_problem(_module(TESSERACT), {"seals": early})
    # what the game itself words: a round that is not a whole number, a time that cannot be read
    odd = [{"n": 1, "round": "soon", "at": _at(near)}, {"n": 2, "round": far, "at": "yesterday"}]
    assert beacon_game.turn_window_problem(_module(SPILLWAY), {"moves": odd}) == ""
    # no draw per turn: nothing to check
    assert beacon_game.turn_window_problem(_module(BARGAIN), {"moves": moves}) == ""


@needs_check
def test_drand_signed_takes_a_round_as_stored_and_refuses_what_is_not_one(monkeypatch):
    asked = []
    monkeypatch.setattr(beacon, "verify", lambda r, s: asked.append((r, s)) or True)
    assert beacon_game.drand_signed("12", "ab") and beacon_game.drand_signed(12, "ab")
    assert asked == [(12, "ab"), (12, "ab")], "a round written in digits is checked as the number"
    for bad in (True, "x", "-3", 0, None, "1.5"):
        assert not beacon_game.drand_signed(bad, "ab"), bad
    assert len(asked) == 2, "nothing that is not a drand round reaches the BLS check"


@needs_check
def test_the_draws_are_compared_with_the_result_given_and_with_the_sessions_outcome():
    seen = []

    class Game:
        def rand_problem(self, data, players, result):
            seen.append(result)
            return "differs" if (result or {}).get("values") == {"a": 1} else ""
    row, outcome = {"winner": "a"}, {"winner": "a", "values": {"a": 2}}
    assert beacon_game._drawn_problem(Game(), {}, ["a"], row, {"outcome": outcome}) == ""
    assert seen == [row, outcome], "the row first, then the outcome the session serves"
    seen.clear()
    assert beacon_game._drawn_problem(Game(), {}, ["a"], outcome, {"outcome": outcome}) == "" and seen == [outcome], \
        "an outcome that is the result given is compared once"
    seen.clear()
    assert beacon_game._drawn_problem(Game(), {}, ["a"], None, {}) == "" and seen == [None], \
        "a record with neither still asks the game (what it stores is checked against nothing published)"
    assert beacon_game._drawn_problem(Game(), {}, ["a"], row, {"outcome": {"values": {"a": 1}}}) == "differs"


@needs_check
def test_a_game_that_draws_from_no_round_has_no_record_check():
    assert beacon_game.check_record(_module(BLOTTO), {"session_id": "s", "state": {"data": {}}}, {}) is None
