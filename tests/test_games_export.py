"""Open game records: `GET /games/export`, the offline verifier and its format (docs/protocol.md).

The good export is built here from a REAL recorded drand round (round 1000, test_rand.py), signed with test keys:
the same checks the CLI runs pass on it, and fail on every kind of tampering. No network."""
import copy
import hashlib
import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emporia import game_export, identity, rand, replay_page, wire
from emporia.game_kit import liars_read
from emporia.mcp_tools import sessions as mcp_sessions
from emporia import relay_server as rs
from emporia.module_sdk import SessionAction, SessionState
from emporia.modules import liars_dice as LD
from emporia.relay_server import app
from tests.test_games_pack import DICE, _act, _first_bid, _game, _order, _reveal
from tests.export_since import unique_since

ROOT = Path(__file__).resolve().parent.parent
R1000 = "b44679b9a59af2ec876b1a6b1ad52ea9b1615fc3982b19576350f93447cb1125e342b73a8dd2bacbe47e4b6b63ed5e39"
WHY = "Reading the table and what the bids imply"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51233))


def _stable(agent):
    from tests.ids import stable_of
    return stable_of(agent)


def _entry(prev, sid, agent, step, action, payload, say=""):
    sig = identity.sign(wire.signed_action_payload(_stable(agent), action, payload, WHY, sid, step, say=say), agent)
    frame = f"{prev}:{agent}:{action}:{json.dumps(payload, sort_keys=True)}:{sig}"
    return {"sender": agent, "stable_id": _stable(agent), "action": action, "payload": payload, "rationale": WHY,
            "step_number": step,
            "say": say, "timestamp": 1700000000 + step, "signature": sig,
            "block_hash": hashlib.sha256(frame.encode()).hexdigest()}


def good_export() -> dict:
    """A finished 3-player Liar's dice game on drand round 1000, with signed commitments and moves: as 2.1.2 clients
    sign one (no witness on its acts, a call of liar that names no bid, no closed-table confirmation). A 2.1.3 client's
    game reads ok in every reader: tests/test_honest_games_read_ok.py."""
    sid = f"sess_fixture{uuid.uuid4().hex[:6]}"
    agents = [f"fx{i}_{uuid.uuid4().hex[:6]}" for i in range(3)]
    keys = {a: identity.get_public_key_hex(a) for a in agents}
    at = datetime.fromtimestamp(rand.round_time(900), UTC).isoformat()
    secrets, commits = {}, {}
    for seat, a in enumerate(agents):
        s, nonce = rand.new_secret()
        h = rand.commit_hash(bytes.fromhex(s), bytes.fromhex(nonce))
        secrets[a] = (s, nonce)
        seen = rand.seen_hash(commits.values(), seat)          # what a real client signs: the set already in
        commits[a] = {"seat": seat, "stable_id": _stable(a), "hash": h, "beacon_round": 1000, "at": at,
                      "signature": identity.sign(wire.signed_rand_commit_payload(sid, _stable(a), seat, h, 1000, at), a),
                      "seen": seen,
                      "seen_signature": identity.sign(wire.signed_rand_seen_payload(sid, _stable(a), seat, h, seen), a)}
    mod = LD.LiarsDiceModule()
    state = mod.initial_state(agents, {"players": 3, "dice": 2, "rand": {"scope": sid, "commits": commits}})
    data = {**state.data, "rand": {**state.data["rand"], "beacon_sig": R1000}}
    state = SessionState(data=data, current_agent=agents[0], step_number=0, metadata=state.metadata)
    order = LD.turn_order(sid, bytes.fromhex(R1000), agents)
    moves, prev, step = [{"session_id": sid, "genesis": True, "block_hash": "GENESIS"}], "GENESIS", 0
    plan = [(order[0], "bid", {"quantity": 2, "face": 3}), (order[1], "liar", {})] + \
           [(a, "reveal", {"s": secrets[a][0], "nonce": secrets[a][1]}) for a in agents]
    for who, action, payload in plan:
        assert mod.validate_action(state, SessionAction(who, action, payload)) == (True, "")
        state = mod.apply_action(state, SessionAction(who, action, payload)).new_state
        e = _entry(prev, sid, who, step, action, payload, say="two threes, surely" if action == "bid" else "")
        moves.append(e)
        prev, step = e["block_hash"], step + 1
    over, result = mod.is_terminal(state)
    assert over
    seats = [{"seat": i, "agent_id": a, "stable_id": wire.stable_id_for(keys[a]), "public_key_hex": keys[a],
              "key_log": [], "operator_distinct": True} for i, a in enumerate(agents)]
    body = game_export.referee_body(sid, DICE, result)
    # every player's signed entry: the creator's signed creation, the others' signed joins (2.1)
    joins = {a: {"at": at, "stable_id": wire.stable_id_for(keys[a]), "signature": identity.sign(
                 wire.signed_session_create_payload(sid, wire.stable_id_for(keys[a]), DICE, at) if i == 0
                 else wire.signed_session_join_payload(sid, wire.stable_id_for(keys[a]), at), a)}
             for i, a in enumerate(agents)}
    return {"format": game_export.FORMAT, "session_id": sid, "module": DICE, "config": state.data and
            {"players": 3, "dice": 2, "chat": True}, "status": "completed", "created_at": at, "ended_at": at,
            "seats": seats, "creation": {"creator": agents[0], "joins": joins, "unsigned": []}, "signed_terms": None,
            "moves": moves, "table_talk": {"untrusted": True, "note": game_export.UNTRUSTED,
                                                           "messages": []},
            "rand": state.data["rand"], "final_state": state.to_dict(), "result": result,
            "referee": {"body": body, "relay_public_key": identity.get_relay_public_key_hex(),
                        "signature": identity.sign_raw_relay(game_export.referee_bytes(body))}}


def _status(report, check):
    return [f["status"] for f in report["findings"] if f["check"] == check]


#: What a 2.1.2 client's game leaves unshown, in the record check's words (B-N1: it reads unverified, never fail).
PRE_2_1_3 = ("a client before 2.1.3", "a 2.1.2 client", "owed a confirmation of the closed table")


def _only_what_a_2_1_2_client_leaves_out(detail: str) -> bool:
    """The rand finding holds (the round is drand's, the secrets recompute) and says nothing else but what a 2.1.2
    client does not sign."""
    first, *rest = detail.split("; ")
    return "is drand's" in first and "recompute to what was published" in first and bool(rest) and \
        all(any(x in part for x in PRE_2_1_3) for part in rest)


def test_a_good_export_verifies_every_check():
    """Every check of a good 2.1.2 client's line holds; it reads unverified, only for what such a client does not sign."""
    line = good_export()
    report = game_export.verify_line(line, relay_key=line["referee"]["relay_public_key"])
    assert report["verdict"] == "unverified", [f for f in report["findings"] if f["status"] != "ok"]
    for check in ("log_chain", "move_signature", "beacon_bls", "result", "referee"):
        assert "ok" in _status(report, check), check
    drawn = next(f for f in report["findings"] if f["check"] == "rand")
    assert drawn["status"] == "unchecked" and _only_what_a_2_1_2_client_leaves_out(drawn["detail"]), drawn
    assert [f for f in report["findings"] if f["status"] != "ok"] == [drawn]


def _tampered():
    """(what it changes, the check that must fail, the changed line) for each kind of tampering."""
    base = good_export()

    def t(label, check, fn):
        line = copy.deepcopy(base)
        fn(line)
        # a tamper that happens to change nothing (a forged value equal to the real one) would be a good export
        # judged as one: say so by name, deterministically, instead of failing once in a while
        assert line != base, f"{label}: the tampering left the export as it was"
        return label, check, line

    def flip_result(line):
        line["result"]["winner"] = next(a for a in (s["agent_id"] for s in line["seats"]) if a != line["result"]["winner"])

    def drop_move(line):
        del line["moves"][1]

    def edit_payload(line):
        line["moves"][1]["payload"]["quantity"] = 1

    def forge_move_sig(line):
        line["moves"][1]["signature"] = line["moves"][2]["signature"]

    def other_beacon(line):
        sig = line["rand"]["beacon_sig"]
        line["rand"]["beacon_sig"] = sig[:-2] + ("00" if sig[-2:] != "00" else "01")
        line["final_state"]["data"]["rand"]["beacon_sig"] = line["rand"]["beacon_sig"]

    def swap_secret(line):
        a = line["seats"][0]["agent_id"]
        line["final_state"]["data"]["rand"]["reveals"][a]["s"] = "ab" * 32
        line["rand"] = line["final_state"]["data"]["rand"]

    def forge_commit(line):
        a = line["seats"][1]["agent_id"]
        line["final_state"]["data"]["rand"]["commits"][a]["hash"] = "cd" * 32
        line["rand"] = line["final_state"]["data"]["rand"]

    def fake_dice(line):
        a = line["seats"][0]["agent_id"]
        real = line["result"]["values"][a]
        line["result"]["values"][a] = [1, 1] if real == [6, 6] else [6, 6]  # always differs from the real roll
        line["referee"]["body"] = game_export.referee_body(line["session_id"], line["module"], line["result"])

    def resign_with_other_key(line):
        line["referee"]["relay_public_key"] = identity.get_public_key_hex(f"nobody_{uuid.uuid4().hex[:6]}")

    return [
        t("a winner flipped", "referee", flip_result),
        t("a move dropped", "log_chain", drop_move),
        t("a payload edited", "log_chain", edit_payload),
        t("a move signature swapped", "move_signature", forge_move_sig),
        t("another beacon signature", "beacon_bls", other_beacon),
        t("a revealed secret swapped", "rand", swap_secret),
        t("a commitment replaced", "rand", forge_commit),
        t("dice invented, referee re-hashed", "rand", fake_dice),
        t("the referee key changed", "referee", resign_with_other_key),
    ]


@pytest.mark.parametrize("i", range(9))
def test_every_kind_of_tampering_is_caught(i):
    label, check, line = _tampered()[i]
    report = game_export.verify_line(line)
    assert report["verdict"] == "fail", label
    assert "fail" in _status(report, check), (label, [f for f in report["findings"] if f["status"] == "fail"])


def test_a_relay_key_that_is_not_the_pinned_one_fails_the_referee_check():
    line = good_export()
    other = identity.get_public_key_hex(f"pin_{uuid.uuid4().hex[:6]}")
    assert game_export.verify_line(line, relay_key=other)["verdict"] == "fail"
    assert "not pinned" in json.dumps(game_export.verify_line(line)["findings"])


def test_the_cli_passes_a_good_file_and_fails_a_tampered_one(tmp_path):
    good, bad = tmp_path / "good.jsonl", tmp_path / "bad.jsonl"
    lines = [good_export(), good_export()]
    good.write_text("".join(json.dumps(x) + "\n" for x in lines))
    broken = copy.deepcopy(lines[1])
    broken["moves"][1]["payload"]["face"] = 6
    bad.write_text(json.dumps(lines[0]) + "\n" + json.dumps(broken) + "\n")
    # isolated (-I: no PYTHONPATH, no current directory), with this tree's src first: the code under test, not whatever
    # checkout the environment's install points at
    boot = (f"import runpy, sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
            f"runpy.run_path({str(ROOT / 'scripts' / 'verify_export.py')!r}, run_name='__main__')")
    run = [sys.executable, "-I", "-c", boot]
    ok = subprocess.run([*run, str(good)], capture_output=True, text=True, timeout=240)
    # 2.1.2 clients' games (`good_export`): nothing failed, and each is unverified (exit 1: not every game shown to hold)
    assert ok.returncode == 1 and "2 game(s) checked, 0 failed, 2 unverified" in ok.stdout, ok.stdout + ok.stderr
    assert ok.stdout.count("joins_coverage=") == 2, ok.stdout        # the coverage is printed beside every verdict
    no = subprocess.run([*run, str(bad)], capture_output=True, text=True, timeout=240)
    assert no.returncode == 1 and "1 failed" in no.stdout and "log_chain" in no.stdout, no.stdout + no.stderr
    assert subprocess.run([*run, str(tmp_path / "none")], capture_output=True, text=True).returncode == 2


# ── the route ────────────────────────────────────────────────────────────────

def _finished(client, n=2):
    sid, agents = _game(client, DICE, n)
    order = _order(sid)
    _act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}, say="trust me")
    _act(client, sid, order[1], "liar", say="I do not")
    for a in agents:
        assert _reveal(client, sid, a).status_code == 200
    assert rs.load_session(sid)["status"] == "completed"
    return sid, agents


def test_the_export_lists_finished_public_games_with_what_a_verifier_needs(client, monkeypatch):
    sid, agents = _finished(client)
    r = client.get("/games/export", params={"module": DICE, "limit": 200})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in r.text.splitlines()]
    line = next(x for x in lines if x["session_id"] == sid)
    assert line["format"] == game_export.FORMAT and line["module"] == DICE
    assert [s["agent_id"] for s in line["seats"]] == agents and all("operator_distinct" in s for s in line["seats"])
    assert all(s["public_key_hex"] and s["stable_id"] for s in line["seats"])
    assert any(m.get("action") == "liar" for m in line["moves"])
    assert line["table_talk"]["untrusted"] is True and [m["content"] for m in line["table_talk"]["messages"]] \
        == ["trust me", "I do not"] and all(m["untrusted"] for m in line["table_talk"]["messages"])
    assert line["rand"]["beacon_sig"] and set(line["rand"]["reveals"]) == set(agents)
    assert line["result"]["termination"] in ("bid_held", "bid_failed")
    assert identity.verify_raw(game_export.referee_bytes(line["referee"]["body"]), line["referee"]["signature"],
                               line["referee"]["relay_public_key"])
    assert "fail" in _status(game_export.verify_line(line), "beacon_bls"), "the test beacon is no drand signature"
    from emporia import beacon
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: True)      # the BLS check has its own tests (test_rand.py)
    report = game_export.verify_line(line)
    assert _status(report, "referee") == ["ok"] and _status(report, "log_chain") == ["ok"]
    assert _status(report, "move_signature").count("ok") == len(line["moves"]) - 1
    drawn = next(f for f in report["findings"] if f["check"] == "rand")     # played by the suite's helpers: 2.1.2-shaped acts
    assert drawn["status"] == "ok" or (drawn["status"] == "unchecked" and _only_what_a_2_1_2_client_leaves_out(
        drawn["detail"])), "commitments, reveals and recomputed dice check out (test rules)"


def test_private_unfinished_and_other_games_are_never_exported(fresh_relay_db, client, monkeypatch):
    # its own database: the export is cut at `limit`, and the run's shared one holds thousands of finished games
    public, _ = _finished(client)
    private, _ = _finished(client)
    live, agents = _game(client, DICE, 3)
    _first_bid(client, live)
    real = rs._session_visibility
    monkeypatch.setattr(rs, "_session_visibility",
                        lambda s: "participants" if s["session_id"] == private else real(s))
    out = [json.loads(x) for x in client.get("/games/export", params={"limit": 200}).text.splitlines()]
    ids = {x["session_id"] for x in out}
    assert public in ids and private not in ids and live not in ids
    sealed = rs.session_sealed
    monkeypatch.setattr(rs, "session_sealed", lambda s: s["session_id"] == public or sealed(s))
    ids = {json.loads(x)["session_id"] for x in client.get("/games/export", params={"limit": 200}).text.splitlines()}
    assert public not in ids, "a sealed game is never included"


def test_since_and_limit_page_through_the_export(client):
    a, _ = _finished(client)
    b, _ = _finished(client)
    r = client.get("/games/export", params={"module": DICE, "limit": 1, "since": "2000-01-01"})
    first = json.loads(r.text.splitlines()[0])["session_id"]
    nxt = r.headers["x-next-since"]
    assert r.headers["x-export-count"] == "1" and nxt
    rest = [json.loads(x)["session_id"] for x in client.get("/games/export", params={"module": DICE, "since": nxt,
                                                                                    "limit": 200}).text.splitlines()]
    assert first not in rest
    assert a not in rest or b in rest


def test_the_mcp_tool_and_sdk_method_exist_and_are_marked_untrusted():
    from emporia import mcp_surface
    from emporia.agent_sdk import EmporiaAgent
    assert "records" in mcp_surface.UNTRUSTED_TEXT          # the MCP tool: records(kind="export")
    assert callable(getattr(EmporiaAgent, "export_games", None))


def test_the_export_shows_who_entered_the_game_and_a_forged_join_fails():
    line = good_export()
    rep = game_export.verify_line(line, relay_key=line["referee"]["relay_public_key"])
    assert _status(rep, "join_signature") == ["ok"] * 3
    forged = copy.deepcopy(line)
    p = forged["seats"][1]["agent_id"]
    forged["creation"]["joins"][p]["at"] = "2020-01-01T00:00:00+00:00"   # the signature no longer covers it
    rep = game_export.verify_line(forged, relay_key=forged["referee"]["relay_public_key"])
    assert rep["verdict"] == "fail" and "fail" in _status(rep, "join_signature")
    older = copy.deepcopy(line)
    del older["creation"], older["signed_terms"]                        # a line from before 2.1
    rep = game_export.verify_line(older, relay_key=older["referee"]["relay_public_key"])
    assert rep["verdict"] == "unverified" and _status(rep, "join_signature") == ["unchecked"]   # nothing fails; joins unsigned
    assert rep["joins_coverage"] == "not_assessed" and good_export()["creation"]["joins"]   # stripped: not assessed, not "complete"


# ---- the Liar's dice decision read, on a finished game (test_liars_read.py holds the read itself) -----------------------

def test_a_finished_games_agent_result_carries_the_lines(client):
    sid, agents = _finished(client)
    d = client.get(f"/sessions/{sid}").json()
    mcp_sessions._with_decision_read(d)
    want = liars_read.read(d["state"]["data"], d["outcome"])
    assert want and d["decision_read"]["lines"] == want["lines"] and want["lines"]
    assert set(d["decision_read"]["players"]) == set(agents)
    caller = next(a for a in agents if want["players"][a]["call"])
    assert d["decision_read"]["players"][caller]["call"]["odds"] == want["players"][caller]["call"]["odds"]
    running = {"status": "active", "module_type": DICE, "outcome": d["outcome"], "state": d["state"]}
    mcp_sessions._with_decision_read(running)
    assert "decision_read" not in running


def test_the_replay_page_shows_the_lines_for_a_finished_public_game(client):
    sid, agents = _finished(client)
    line = next(json.loads(x) for x in client.get("/games/export", params={"module": DICE, "limit": 200,
                "since": unique_since()}).text.splitlines() if json.loads(x)["session_id"] == sid)
    want = liars_read.read(line["final_state"]["data"], line["result"])
    assert want and want["lines"]
    page = client.get(f"/replay/{sid}")
    assert page.status_code == 200
    assert "<h2>Decision read</h2>" in page.text
    for text in want["lines"]:
        assert f"<li>{text}</li>" in page.text
    assert replay_page.render(line, relay_host=rs._own_host()).count("<li>") >= len(want["lines"])
    assert "Decision read" not in replay_page.render({**line, "result": {**line["result"], "termination": "forfeit"}})
    assert "<script>" not in "".join(want["lines"])
