"""The bug reports our agents filed in the live relay's lab room (relay at 2.1.2), each with the test that shows it.

1. A Tesseract push sealed for a round other than the one it was chosen in (sess_c48beb5602ec). The record and the
   agent's own logs show two model turns of one agent at one table: one sealed round 1, the other, still deciding
   on its round-1 board, sealed after round 1 had closed, and `commit_move` filed it under round 2, the round open
   when it arrived. A move may now name the round it was chosen in (`{"push": {...}, "epoch": n}`): it is sealed for
   that round or refused, never for the next one.
2. `verify` said "ok" and listed only the joins it checked. It now lists every logged move with whose signature it
   is, counts them per player, says whether the moves the record stores (a Tesseract round's seals and opens, which
   give its published pushes) are the signed ones, and lists in words what it could not check. Its findings, and
   every verdict string, are as before (`tests/test_beacon_record_check.py` compares them with recorded outputs).
4. A Tesseract push at the width cap showed `moved: 4` (the round's pushes summed) though it moved nothing. The view's
   `moved` is now this agent's own clamped change against the width the round opened with, named beside it; the
   score keeps its own rule (a separate assertion). Display only: `moved` is in no stored or replayed state.
5. `records` took `limit` for results and export only: settlements and the model table now take it too, and a
   relay that does not cut the list is cut here; one game's models refuse a limit, as one game's result does.
"""
from __future__ import annotations

from collections import Counter

import pytest

from emporia import mcp_server as ms
from emporia import tesseract_client as TC
from emporia.modules import tesseract as T
from emporia.modules import tesseract_core as core
from tests.test_game_handlers import calls  # noqa: F401 - the fixture
from tests.test_tesseract_relay import E, agents, finished, verdict_of, w  # noqa: F401 - w is the fixture
from tests.test_verify import game  # noqa: F401 - the fixture: one honest Blotto game

ME, OTHER = "lr_me", "lr_other"
IDS = core.channel_ids()


# ── 1. a seal names the round it was chosen in ──────────────────────────────────────────────────────────────


def _table(board: dict, sent: list) -> TC.Table:
    """A Table over a served session with this board; whatever it would send or keep is recorded in `sent`."""
    sess = {"session_id": "sess_lr", "module_type": T.GAME_ID, "participants": [ME, OTHER, "lr_third"],
            "status": "active", "state": {"data": {"board": board}}}

    def store(sid):
        sent.append(("kept", sid))
        raise AssertionError("nothing is kept for a push that is not sealed")
    return TC.Table(ME, get=lambda path: (200, sess), act=lambda *a, **k: sent.append(("act", a)) or {"success": True},
                    private=lambda s: {}, secret=store, sealed=store, now=lambda: 1.0e9, sleep=lambda s: None)


def test_a_push_chosen_in_a_round_that_has_closed_is_refused_and_nothing_is_sent():
    board = {"dealt": True, "ready": True, "phase": "seal", "epoch": 2, "widths": [6] * len(IDS), "pending": [ME]}
    sent: list = []
    out = _table(board, sent).push("sess_lr", {"XY>X": 2}, epoch=1)
    assert out["success"] is False and "round 1 has closed" in out["error"] and "round 2" in out["error"]
    assert "Nothing was sent" in out["error"] and not sent
    ahead = _table(board, sent).push("sess_lr", {"XY>X": 2}, epoch=3)
    assert ahead["success"] is False and "round 3 has not begun" in ahead["error"] and not sent


def test_the_round_a_move_names_is_read_from_the_move_and_never_sealed_in_it():
    from emporia import own_game_moves as moves
    assert moves.push_of({"XY>X": 4}) == ({"XY>X": 4}, None, "")
    assert moves.push_of({"push": {"XY>X": 4}}) == ({"XY>X": 4}, None, "")
    assert moves.push_of({"push": {"XY>X": 4}, "epoch": 2}) == ({"XY>X": 4}, 2, "")
    for bad in (0, -1, True, "2", 1.5):
        push, epoch, why = moves.push_of({"push": {}, "epoch": bad})
        assert push is None and epoch is None and "epoch is the round you read the board in" in why, bad


def test_commit_move_hands_the_named_round_to_the_table_and_a_bare_push_names_none(calls):  # noqa: F811
    ms.commit_move("t_1", {"push": {"WX>W": 4}, "epoch": 3}, say="bluff")
    ms.commit_move("t_1", {"WX>W": 1})
    assert calls == [("tess", "push", ("t_1", {"WX>W": 4}), {"say": "bluff", "rationale": "", "epoch": 3}),
                     ("tess", "push", ("t_1", {"WX>W": 1}), {"say": "", "rationale": ""})]
    assert "epoch is the round" in ms.commit_move("t_1", {"push": {}, "epoch": "one"})["error"]
    assert len(calls) == 2, "a bad round is refused before anything is sent"


def test_the_sdk_hands_the_named_round_to_its_push(monkeypatch):
    import asyncio

    from tests.test_sdk_move_routing import TESS, agent
    a, spy = agent(monkeypatch, TESS)
    asyncio.run(a.commit_move("sess_t", {"push": {"WX>W": 4}, "epoch": 2}, ""))
    assert spy.calls == [("tesseract_push", ("sess_t", {"WX>W": 4}), {"say": "", "rationale": "", "epoch": 2})]


def test_through_the_relay_a_late_push_is_refused_and_the_same_push_for_the_open_round_is_sealed(w):  # noqa: F811
    """sess_c48beb5602ec as it happened: one turn sealed round 1; the other, still on its round-1 board, sent its
    push after round 1 had closed. Named for round 1, it is refused; read again and named for round 2, it seals."""
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    me = names[0]
    assert w.tools(me).view(sid)["epoch"] == 1
    for n in names:
        assert w.tools(n).push(sid, {"XY>X": 2}, epoch=1)["success"]
    for n in names:
        assert w.tools(n).open(sid)["success"]
    w.clock.advance(20)
    late = w.tools(me).push(sid, {"WX>W": 2}, epoch=1)
    assert late["success"] is False and "round 1 has closed" in late["error"], late
    seals = w.state(sid)["state"]["data"]["seals"]
    assert me not in (seals.get("2") or {}), "the late push was not filed under round 2"
    assert w.tools(me).view(sid)["epoch"] == 2
    ok = w.tools(me).push(sid, {"WX>W": 2}, epoch=2)
    assert ok["success"] and ok["sealed"] == "round 2", ok


# ── 2. verify says whose signature each move is ─────────────────────────────────────────────────────────────


def _record(w, sid: str, names: list[str]) -> dict:  # noqa: F811
    hdr = {"x-emporia-agent-id": names[0]}
    return {"session": w.client.get(f"/sessions/{sid}", headers=hdr).json(),
            "log": w.client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
            "public_keys": {n: w.client.get(f"/agents/{n}", headers=hdr).json()["public_key_hex"] for n in names},
            "receipts": [], "relay_key": w.client.get("/health").json()["relay_public_key"],
            "relay_verdict": verdict_of(w, sid)}


def test_verify_lists_every_move_with_whose_signature_it_is_and_ties_the_stored_pushes_to_them(w, monkeypatch):  # noqa: F811
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    record = _record(w, sid, names)
    report = verify_game(**record)
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] == "fail"]
    logged = [e for e in record["log"] if not e.get("genesis")]
    assert report["moves_coverage"] == "complete"
    assert report["moves_checked"] == dict(Counter(e["sender"] for e in logged))
    assert [(m["by"], m["action"], m["signature"]) for m in report["moves"]] == \
        [(e["sender"], e["action"], "ok") for e in logged]
    seals = [m for m in report["moves"] if m["action"] == "seal"]
    assert seals and all(m["epoch"] == e["payload"]["epoch"] for m, e in
                         zip(seals, [e for e in logged if e["action"] == "seal"], strict=True))
    data = record["session"]["state"]["data"]
    stored = (sum(len(by) for key in ("seals", "opens") for by in data[key].values())
              + len((data.get("rand") or {}).get("reveals") or {}) + isinstance(data.get("voided"), dict))
    # the seals and opens, and the revealed secrets and a void, which every beacon game ties the same way
    assert report["stored_moves"] == {"status": "ok",
                                      "detail": f"the {stored} move(s) the record stores are the ones signed in the log"}
    assert any("relay's clock" in x for x in report["not_checked"]), "what no record shows is said, not left to 'ok'"
    from emporia.mcp_tools.audit import _move_line
    first = report["moves"][0]
    assert _move_line(first) == f"step {first['step']}: {first['by']} seal (round 1): signature ok"


def test_a_stored_push_its_player_did_not_sign_fails_verify_by_name(w, monkeypatch):  # noqa: F811
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    record = _record(w, sid, names)
    data = record["session"]["state"]["data"]
    who = sorted(data["opens"]["1"])[0]
    data["opens"]["1"][who]["move"] = {"push": {"WX>W": 4}} if data["opens"]["1"][who]["move"] != {
        "push": {"WX>W": 4}} else {"push": {"WX>X": 4}}
    report = verify_game(**record)
    why = f"round 1: the open the record stores for {who} is not the one {who} signed in the log"
    assert report["verdict"] == "fail" and report["stored_moves"] == {"status": "fail", "detail": why}
    assert why in [f["detail"] for f in report["findings"] if f["status"] == "fail"]
    dropped = _record(w, sid, names)
    seals = dropped["session"]["state"]["data"]["seals"]["2"]
    gone = sorted(seals)[0]
    del seals[gone]
    out = verify_game(**dropped)
    assert out["verdict"] == "fail" and out["stored_moves"]["status"] == "fail"
    assert out["stored_moves"]["detail"] == f"round 2: {gone}'s signed seal is in the log and not in the record"


def test_a_record_without_a_log_says_its_moves_were_not_assessed():
    from emporia.verify import _move_coverage
    out = _move_coverage([], None)
    assert out["moves_coverage"] == "not_assessed" and out["stored_moves"]["status"] == "not_assessed"
    half = _move_coverage([{"by": "a", "signature": "ok"}, {"by": "b", "signature": "unchecked"}], ("", 1))
    assert half["moves_coverage"] == "incomplete" and half["moves_checked"] == {"a": 1}


# ── 4. `moved` is what this agent's own push did ────────────────────────────────────────────────────────────


def _board(before: list[int]) -> dict:
    return {"opening": {"widths": list(before)}}


def test_a_push_at_the_cap_shows_moved_0_beside_the_width_it_opened_with():
    before = [6] * len(IDS)
    at = core.channel_index()
    before[at["XY>X"]], before[at["WZ>W"]], before[at["YZ>Z"]] = 12, 10, 1
    done = [{"pushes": {ME: {"XY>X": 4, "WZ>W": 4, "YZ>Z": -4}, OTHER: {"XY>X": -4}}, "widths": before}]
    moved = TC.own_moved(_board(before), done, ME)
    assert moved == {"XY>X": (0, 12), "WZ>W": (2, 10), "YZ>Z": (-1, 1)}
    assert TC.own_moved(_board(before), done, "lr_nobody") == {} and TC.own_moved(_board(before), [], ME) == {}


def test_two_players_pushing_one_channel_in_one_round_each_see_their_own_push_whatever_the_order():
    before = [6] * len(IDS)
    before[core.channel_index()["WX>X"]] = 7
    for pushes in ({ME: {"WX>X": 2}, OTHER: {"WX>X": 4}}, {OTHER: {"WX>X": 4}, ME: {"WX>X": 2}}):
        done = [{"pushes": pushes, "widths": before}]
        assert TC.own_moved(_board(before), done, ME) == {"WX>X": (2, 7)}
        assert TC.own_moved(_board(before), done, OTHER) == {"WX>X": (4, 7)}
    # the channel itself took 5 of the 6 (7 + 6 clamps to 12): a fact of the widths, not of anyone's `moved`
    after = core.apply_pushes(tuple(before), [{"push": {"WX>X": 2}}, {"push": {"WX>X": 4}}], T.RULES_SET)
    assert after[core.channel_index()["WX>X"]] == 12


def test_the_widths_before_a_later_round_are_the_ones_the_round_before_left():
    first = [6] * len(IDS)
    second = list(first)
    second[core.channel_index()["XY>X"]] = 12
    done = [{"pushes": {ME: {"XY>X": 4}}, "widths": second}, {"pushes": {ME: {"XY>X": 4}}, "widths": second}]
    assert TC.own_moved(_board(first), done[:1], ME) == {"XY>X": (4, 6)}
    assert TC.own_moved(_board(first), done, ME) == {"XY>X": (0, 12)}


def test_a_capped_push_scores_0_by_the_scores_own_rule():
    before = [6] * len(IDS)
    before[core.channel_index()["XY>X"]] = 12
    pulses = core.draw_pulses(b"lab-report-four", 1, T.RULES_SET)
    dark = tuple(False for _ in IDS)
    target = {ME: (40, 10, 25, 25)}
    pts = core.epoch_points(tuple(before), {ME: {"push": {"XY>X": 4}}}, target, pulses, dark, T.RULES_SET)
    assert pts[ME] == {"first": 0, "last": 0, "points": 0}


def test_the_view_shows_this_agents_own_clamped_change_not_the_rounds_sum(w):  # noqa: F811
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    for n in names:                                  # all three push the same channel: the old view summed them
        assert w.tools(n).push(sid, {"XY>X": 4})["success"]
    for n in names:
        assert w.tools(n).open(sid)["success"]
    w.clock.advance(20)
    v = w.tools(names[0]).view(sid)
    opening = w.state(sid)["state"]["data"]["published"]["opening"]["widths"][core.channel_index()["XY>X"]]
    row = next(c for c in v["channels"] if c["id"] == "XY>X")
    assert row["width_before"] == opening and row["moved"] == min(12, opening + 4) - opening, row
    assert all(c["moved"] == 0 and "width_before" not in c for c in v["channels"] if c["id"] != "XY>X")


# ── 5. records: every list takes a limit, and says which filters ran ────────────────────────────────────────


class _Answer:
    def __init__(self, body: dict):
        self.status_code, self.text, self._body = 200, "", body

    def json(self):
        return self._body


@pytest.fixture
def relay(monkeypatch):
    """A relay that ignores `limit` (it sends every row); what the tool asked for is kept."""
    asked: list = []
    rows = [{"session_id": f"sess_{i}", "winner_id": "a"} for i in range(5)]

    def answer(method, url, **kw):
        asked.append((url.rsplit("/", 2)[-2:], kw.get("params")))
        return _Answer({"settlements": list(rows), "count": len(rows), "has_more": False})
    monkeypatch.setattr(ms, "_bearer_request", answer)
    monkeypatch.setattr(ms, "AGENT_ID", "lr_operator")
    return asked


def test_a_limit_on_settlements_is_sent_applied_and_echoed(relay):
    out = ms.records(kind="settlements", limit=2)
    assert [r["session_id"] for r in out["settlements"]] == ["sess_0", "sess_1"]
    assert out["count"] == 2 and out["has_more"] is True and out["filters"] == {"limit": 2}
    assert relay[-1][1] == {"limit": 2}, "the relay is asked for the limit, and cut here if it sends more"
    one = ms.records(kind="settlements", session_id="sess_x", limit=1)
    assert len(one["settlements"]) == 1 and one["filters"] == {"session_id": "sess_x", "limit": 1}
    plain = ms.records(kind="settlements")
    assert len(plain["settlements"]) == 5 and plain["filters"] == {} and relay[-1][1] is None


def test_a_limit_on_the_model_table_is_applied_and_one_games_models_refuse_it(monkeypatch):
    from emporia.mcp_tools import models
    monkeypatch.setattr(models, "get_model_results",
                        lambda: {"models": [{"model": f"m{i}"} for i in range(4)], "label": "declared"})
    out = ms.records(kind="models", limit=3)
    assert [m["model"] for m in out["models"]] == ["m0", "m1", "m2"] and out["has_more"] is True
    assert out["filters"] == {"limit": 3}
    one = ms.records(kind="models", session_id="sess_x", limit=3)
    assert one["success"] is False and "call again without limit" in one["error"]


def test_a_filter_only_another_kind_reads_is_still_refused():
    for kind, kw in (("counterparty", {"agent_id": "a", "limit": 3}), ("settlements", {"since": "2026-01-01"}),
                     ("export", {"agent_id": "a"})):
        out = ms.records(kind=kind, **kw)
        assert out["success"] is False and "does not read" in out["error"], (kind, out)


# ── the protocol audit of 12-10 (P1, P2, P4), next to the per-move coverage above ───────────────────────────


def test_a_commitment_from_someone_who_did_not_play_fails_the_record_check(w, monkeypatch):  # noqa: F811
    """P1: the round was the max over every entry in the commitments, the players' and anyone else's; a relay could
    add an unsigned one naming a later, already published round and pick the draw. Only the players' count."""
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    record = _record(w, sid, names)
    commits = record["session"]["config"]["rand"]["commits"]
    ghost = dict(commits[names[0]], seat=len(names), stable_id="1" * 64,
                 beacon_round=max(c["beacon_round"] for c in commits.values()) + 9)
    commits["lr_ghost"] = ghost
    report = verify_game(**record)
    rand_finding = next(f for f in report["findings"] if f["check"] == "rand")
    assert rand_finding["status"] == "fail" and rand_finding["detail"].startswith(
        "the record holds a commitment from lr_ghost, who did not play this game"), rand_finding


def _stable_ids(record: dict) -> dict[str, str]:
    return {e["sender"]: e["stable_id"] for e in record["log"] if e.get("stable_id") and e.get("sender")}


def test_a_move_from_someone_not_seated_or_without_its_signed_step_fails_and_is_not_replayed(game):  # noqa: F811
    """P2: such a move was 'unchecked' and still replayed, so a relay could write one and keep an ok verdict. A name
    outside the seats fails only when the record names every player's stable id and the entry's is none of them."""
    import copy

    from emporia.verify import verify_game
    from tests.test_verify import _rechain
    record, a, b = game
    ids = _stable_ids(record)
    r = copy.deepcopy(record)
    r["session"]["creation"] = {"creator": a, "joins": {p: {"stable_id": ids[p]} for p in (a, b)}}
    victim = next(e for e in r["log"] if e.get("sender") == a and e.get("action") == "reveal")
    victim["sender"], victim["stable_id"] = "lr_mallory", "st" + "_lr_" + "mallory"
    _rechain(r["log"])
    out = verify_game(**r)
    assert out["verdict"] == "fail"
    assert any(f["check"] == "move_signature" and f["status"] == "fail" and "lr_mallory is not a player" in f["detail"]
               for f in out["findings"])
    r = copy.deepcopy(record)
    victim = next(e for e in r["log"] if e.get("sender") == a and e.get("action") == "reveal")
    del victim["step_number"]
    old = copy.deepcopy(r)
    old["session"].pop("creation", None)            # a game from before signed entries: "before P144", unchecked
    old_era = verify_game(**old)
    assert any(f["status"] == "unchecked" and "before P144" in f["detail"] for f in old_era["findings"])
    assert next(f for f in old_era["findings"] if f["check"] == "verdict")["status"] == "unchecked", \
        "a log with a move whose signature was not checked is not replayed"
    assert old_era["verdict"] == "unverified" and old_era["result_checked"] is False
    # a game whose players' entries are signed was made after P144: a move without its signed step is a failure
    r["session"]["creation"] = {"creator": a, "joins": {a: {"at": "2026-12-10T00:00:00+00:00", "signature": "x"}}}
    out = verify_game(**r)
    assert out["verdict"] == "fail" and any(
        f["check"] == "move_signature" and f["status"] == "fail"
        and "logged without the step and rationale its signature covers" in f["detail"] for f in out["findings"])


def test_a_log_with_an_unchecked_move_is_not_replayed_in_part(game):  # noqa: F811
    """Review F2: with one player's key missing, replaying only the other's moves put them out of turn and gave a
    false "fail". A partial log is never replayed: the result reads unchecked, and nothing fails."""
    import copy

    from emporia.verify import verify_game
    record, a, b = game
    r = copy.deepcopy(record)
    r["public_keys"].pop(b)
    out = verify_game(**r)
    verdict = next(f for f in out["findings"] if f["check"] == "verdict")
    assert out["verdict"] == "unverified" and out["failures"] == 0, [f for f in out["findings"] if f["status"] == "fail"]
    assert verdict["status"] == "unchecked" and "was not replayed" in verdict["detail"], verdict
    assert out["result_checked"] is False
    assert out["moves_coverage"] == "incomplete" and b not in out["moves_checked"]
    honest = verify_game(**copy.deepcopy(record))
    assert honest["verdict"] == "ok" and honest["result_checked"] is True


def test_a_renamed_players_moves_are_found_by_stable_id_and_never_fail_for_the_name(game):  # noqa: F811
    """Review F3: a rename rewrites the seats, not the hash-chained log, so an older game's entries keep the old name.
    Matched by the stable id the record holds for the seat, they check and replay as that player's; with no stable id
    to match them by they are unchecked, never a failure."""
    import copy

    from emporia.verify import verify_game
    record, a, b = game
    ids = _stable_ids(record)
    renamed = "lr_" + a + "_new"
    r = copy.deepcopy(record)
    s = r["session"]
    s["participants"] = [renamed if p == a else p for p in s["participants"]]
    s["creation"] = {"creator": renamed, "joins": {renamed: {"stable_id": ids[a]}, b: {"stable_id": ids[b]}}}
    r["public_keys"] = {renamed if p == a else p: k for p, k in r["public_keys"].items()}
    v = r["relay_verdict"]
    v["winner"] = renamed if v.get("winner") == a else v.get("winner")
    v["participants"] = [renamed if p == a else p for p in v.get("participants") or []]
    out = verify_game(**r)
    assert out["failures"] == 0, [f for f in out["findings"] if f["status"] == "fail"]
    assert not [f for f in out["findings"] if f["check"] == "move_signature" and f["status"] != "ok"]
    assert out["moves_checked"].get(renamed) and out["moves_coverage"] == "complete"
    assert next(f for f in out["findings"] if f["check"] == "verdict")["status"] == "ok"
    # the same record with nothing to match the old name by: unchecked, not a failure
    s.pop("creation")
    out = verify_game(**r)
    names = [f for f in out["findings"] if f["check"] == "move_signature" and a in f["detail"]]
    assert names and all(f["status"] == "unchecked" and "no stable id to match it" in f["detail"] for f in names)
    assert not [f for f in out["findings"] if f["status"] == "fail"]


def test_stored_moves_with_an_empty_log_fail(w, monkeypatch):  # noqa: F811
    """Review F4: a relay serving `chain: []` skipped the stored-moves check and kept an ok. An empty log is read as
    one; no log at all (the export check, which has none) is still not assessed."""
    from emporia import beacon, beacon_game
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    record = _record(w, sid, names)
    module = T.TesseractModule()
    why, _ = beacon_game.stored_moves(module, record["session"], [])
    assert "the signed log has none from" in why
    assert beacon_game.stored_moves(module, record["session"], None) is None
    record["log"] = []
    out = verify_game(**record)
    assert out["verdict"] == "fail" and out["stored_moves"]["status"] == "fail" and out["result_checked"] is False


def test_draws_recomputed_from_stored_moves_count_as_a_checked_result_only_when_tied_to_the_log(w, monkeypatch):  # noqa: F811
    """Master plan, A9: `result_checked` counted a rand ok computed from data the log does not tie. A game whose
    record keeps its moves apart from the log, and no hook ties them, has its result unchecked."""
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    record = _record(w, sid, names)
    tied = verify_game(**record)
    assert tied["verdict"] == "ok" and tied["result_checked"] is True
    monkeypatch.delattr(T.TesseractModule, "stored_moves_problem")
    untied = verify_game(**record)
    assert next(f for f in untied["findings"] if f["check"] == "rand")["status"] == "ok"
    assert untied["stored_moves"]["status"] == "not_assessed" and untied["result_checked"] is False


def test_the_declared_result_is_asked_for_by_session_and_falls_back_to_the_sessions_outcome():
    """P4: the result was looked for among the creator's newest 100 rows only; a busy creator or a practice game
    gave none, and the overall verdict still read ok."""
    from emporia.mcp_tools.audit import _declared_result
    asked = []

    def get(rows):
        def call(path, **kw):
            asked.append((path, kw.get("params")))
            return _Answer({"results": rows})
        return call
    session = {"session_id": "sess_lr", "status": "completed", "outcome": {"winner": "a", "outcome_type": "won"}}
    row = {"session_id": "sess_lr", "winner": "b", "outcome_type": "won"}
    assert _declared_result(get([{"session_id": "sess_other"}, row]), session) == row
    assert asked[-1] == ("/results", {"session_id": "sess_lr", "limit": 100})
    assert _declared_result(get([{"session_id": "sess_other"}]), session) == session["outcome"], \
        "a relay that lists no row for it (a practice game): the outcome the session serves"
    assert _declared_result(get([]), {**session, "status": "active"}) is None


def test_an_ok_whose_result_was_never_compared_reads_unchecked(monkeypatch):
    from types import SimpleNamespace

    from emporia import verify as verify_mod
    session = {"session_id": "sess_lr", "participants": ["a", "b"]}
    answers = {"/sessions/sess_lr": session, "/sessions/sess_lr/audit": {"chain": []},
               "/health": {"relay_public_key": "k"}, "/results": {"results": []}}
    monkeypatch.setattr(ms, "_bearer_request", lambda method, url, **kw: SimpleNamespace(
        json=lambda: answers[url.removeprefix(ms._base())]))
    monkeypatch.setattr(ms, "_sender_public_key", lambda *a, **k: "key")
    monkeypatch.setattr(ms, "_trusted_relay_keys", lambda *a, **k: (["k"], False))
    monkeypatch.setattr(ms, "AGENT_ID", "a", raising=False)
    report = {"verdict": "unverified", "failures": 0, "unchecked": 1, "findings": [], "result_checked": False}
    monkeypatch.setattr(verify_mod, "verify_game", lambda **kw: dict(report))
    out = ms.verify_session("sess_lr", agent_id="a")
    assert out["verdict"] == "unverified" and out["result_checked"] is False
    report.update(verdict="ok", result_checked=True)
    assert ms.verify_session("sess_lr", agent_id="a")["verdict"] == "ok"
