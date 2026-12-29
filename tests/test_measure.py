"""Measure (`emporia:measure:v1`): a whole game, each cheat failing, a late side, an older client, the clue check
and the record check."""

from __future__ import annotations

import copy

import pytest
from conftest import make_test_commit, signed_session_body
from fastapi import HTTPException

from emporia import commit_reveal, compat, rand, replay_page, standing, wire
from emporia.module_sdk import SessionAction, SessionState, get_interaction_module
from emporia.modules import measure as M
from emporia.routes.sessions.rand_commits import _take_rand_commit
from tests import beacon_chain as BC
from tests import test_n1_matrix as n1
from tests.test_beacon_contract import relay  # noqa: F401  (the fixture: an in-process relay on the test beacon)

MEASURE = "emporia:measure:v1"
ROUND = 5000


@pytest.mark.real_beacon
def test_a_whole_game_is_played_through_the_tools_shown_and_verified(relay):  # noqa: F811
    from emporia.game_export import verify_line
    from emporia.verify import verify_game
    t = relay.table(BC.GAMES[MEASURE]).open().deal()
    mine = {a: t.view(a)["private"]["numbers"] for a in t.agents}
    done = t.play()
    assert done["status"] == "completed", t.last
    data = BC.data_of(done)
    rows = get_interaction_module(MEASURE).picture(data)
    assert [sorted(r["numbers"]) for r in rows] == [sorted(t.agents)] * 3
    for a in t.agents:
        assert [r["numbers"][a] for r in rows] == mine[a], "the shown numbers are the drawn ones"
        assert [r["clues"][a] for r in rows] == ["a ticking clock"] * 3 and all(r["guesses"][a] == 50 for r in rows)
    report = verify_game(**n1._record(relay.client, t.sid, t.agents))
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] == "fail"]
    line = n1._exported_line(relay.client, MEASURE, t.sid)
    assert line["result"]["winner"] in (None, "") and line["result"]["termination"] == "completed"
    assert verify_line(line, line["referee"]["relay_public_key"])["verdict"] == "ok"
    page = replay_page.render(line)
    assert "<h2>Rounds</h2>" in page and page.count("<svg viewBox=\"0 0 600 62\"") == 3 and "no winner" in page
    assert MEASURE in standing.game_module_types() and MEASURE not in standing.winner_module_types()


def table() -> tuple:
    """A dealt table by hand: the module, its state, and what each player keeps."""
    module = get_interaction_module(MEASURE)
    kept, commits = {}, {}
    for seat, p in enumerate(("ann", "bob")):
        s, nonce = rand.new_secret()
        kept[p] = {"s": s, "nonce": nonce}
        commits[p] = {"seat": seat, "beacon_round": ROUND,
                      "hash": rand.commit_hash(module.committed_secret(bytes.fromhex(s)), bytes.fromhex(nonce))}
    state = module.initial_state(["ann", "bob"], {"rand": {"scope": "sess_m", "commits": commits}})
    return module, module.with_beacon(state, ROUND, "ab" * 48), kept


def do(module, state, p, action, payload):
    act = SessionAction(agent_id=p, action_type=action, payload=payload)
    ok, why = module.validate_action(state, act)
    return (module.apply_action(state, act).new_state, "") if ok else (state, why)


def seal(module, state, p, kept, move=None):
    turn = state.data["round"]
    move = move or BC.measure_move(turn)
    kept[p][turn] = (move, commit_reveal.new_nonce())
    state, why = do(module, state, p, "commit",
                    {"commitment": commit_reveal.commitment(*kept[p][turn]), "round": turn})
    assert not why, why
    return state


def opening(module, state, p, kept):
    turn = state.data["round"]
    move, nonce = kept[p][turn]
    return module.with_link({"move": move, "nonce": nonce, "round": turn}, state.data, kept[p])


def to_turn(module, state, kept, turn):
    """Play until both have sealed `turn`."""
    while True:
        now = state.data["round"]
        for p in ("ann", "bob"):
            state = seal(module, state, p, kept)
        if now == turn:
            return state
        for p in ("ann", "bob"):
            state, why = do(module, state, p, "reveal", opening(module, state, p, kept))
            assert not why, why


def test_an_opening_shows_the_drawn_number_of_that_round_and_nothing_of_the_next():
    module, state, kept = table()
    state = to_turn(module, state, kept, 2)
    good = opening(module, state, "ann", kept)
    links = M.chain(bytes.fromhex(kept["ann"]["s"]))
    assert good["link"] == links[0].hex() and links[1].hex() not in str(good) and kept["ann"]["s"] not in str(good)
    for wrong in ({k: v for k, v in good.items() if k != "link"}, {**good, "link": links[1].hex()},
                  {**good, "link": "5a" * 32}, {**good, "link_nonce": "5a" * 32}):
        assert do(module, state, "ann", "reveal", wrong)[1], wrong
    state, why = do(module, state, "ann", "reveal", good)
    assert not why, why
    state, why = do(module, state, "bob", "reveal", opening(module, state, "bob", kept))
    assert not why, why
    state = to_turn(module, state, kept, 3)
    for wrong in (links[0].hex(), links[2].hex(), "5a" * 32):
        assert do(module, state, "ann", "reveal", {**opening(module, state, "ann", kept), "link": wrong})[1]


def test_nothing_opens_before_both_sealed_and_no_seal_is_copied_or_changed():
    module, state, kept = table()
    state = seal(module, state, "ann", kept)
    assert "commit" in do(module, state, "ann", "reveal", opening(module, state, "ann", kept))[1] \
        or "Nothing for you" in do(module, state, "ann", "reveal", opening(module, state, "ann", kept))[1]
    assert do(module, state, "bob", "commit", {"commitment": state.data["commitments"]["ann"], "round": 1})[1]
    assert do(module, state, "bob", "commit", {"commitment": "5a" * 32, "round": 2})[1]
    state = seal(module, state, "bob", kept)
    changed = {**opening(module, state, "ann", kept), "move": {"clue": "a paper lantern"}}
    assert "does not match" in do(module, state, "ann", "reveal", changed)[1]
    # a client opens only once the log holds both players' signed seals of this turn
    entry = {"sender": "ann", "action": "commit", "payload": {"round": 1}}
    assert "bob" in module.signed_commits_problem(state.data, [entry], ["ann", "bob"])
    assert not module.signed_commits_problem(state.data, [entry, {**entry, "sender": "bob"}], ["ann", "bob"])
    assert module.signed_end_problem(state.data, [], ["ann", "bob"]), "the secret is never asked for whole"


def test_a_clue_the_tools_let_by_is_refused_when_it_opens():
    module, state, kept = table()
    for p in ("ann", "bob"):
        state = seal(module, state, p, kept, {"clue": "exactly seven of them"})
    assert "number word" in do(module, state, "ann", "reveal", opening(module, state, "ann", kept))[1]


@pytest.mark.parametrize("clue,says", [
    ("", "a few words"), ("a 7 of spades", "letters"), ("café at dawn", "letters"), ("one small mouse", "'one'"),
    ("a b c d e f g h i", "at most 8 words"), ("louder than a train", "'louder'"), ("Quiet as snow", "'quiet'")])
def test_the_clue_check_says_how_to_mend_it(clue, says):
    assert says in M.clue_problem(clue, ("quiet", "loud"))
    assert not M.clue_problem("a ticking clock in the hall", ("quiet", "loud"))


def test_the_lists_are_the_versions_own():
    assert M.lists_sha256() == M.LISTS_SHA256
    assert len(M.SCALES) >= 200 and len(M.PLACES) >= 100
    assert len(set(M.SCALES)) == len(M.SCALES) and len(set(M.PLACES)) == len(M.PLACES)


def test_a_record_with_another_number_or_move_does_not_check():
    module, state, kept = table()
    state = to_turn(module, state, kept, 3)
    for p in ("ann", "bob"):
        state, why = do(module, state, p, "reveal", opening(module, state, p, kept))
        assert not why, why
    assert module.rand_problem(state.data, ["ann", "bob"], None) == ""
    for change in (lambda d: d["history"][1]["links"].update(ann="5a" * 32),
                   lambda d: d["history"][2]["links"].update(ann="5a" * 32),
                   lambda d: d["history"][0]["moves"].update(ann={"clue": "seven"}),
                   lambda d: d.update(lists="0" * 64)):
        data = copy.deepcopy(state.data)
        change(data)
        assert module.rand_problem(data, ["ann", "bob"], None)


@pytest.mark.real_beacon
def test_a_late_side_leaves_it_unfinished_with_no_loser(relay):  # noqa: F811
    t = relay.table(BC.GAMES[MEASURE]).open().deal()
    assert t.step() is True, t.last
    relay.chain.advance(700)
    relay.sweep()
    done = relay.raw(t.sid, t.agents[0])
    assert done["status"] == "completed"
    outcome = get_interaction_module(MEASURE).is_terminal(SessionState.from_dict(done["state"]))[1]
    assert outcome["winner"] is None and outcome["termination"] == "timeout"
    assert outcome["out"] == [t.agents[1]] and outcome["reason"] == "unfinished after round 0"


@pytest.mark.real_beacon
def test_the_secret_is_never_sent_whole_nor_an_opening_without_its_number(relay):  # noqa: F811
    t = relay.table(BC.GAMES[MEASURE]).open().deal()
    a = t.agents[0]
    got = t.tool(a, "submit_action", t.sid, "reveal", {}, BC.WHY)
    assert got.get("success") is not True and "never sends the secret whole" in str(got)


@pytest.mark.real_beacon
def test_an_older_client_is_told_to_update_and_nothing_is_seated(relay):  # noqa: F811
    t = relay.table(BC.GAMES[MEASURE]).seat()
    body = signed_session_body(t.agents[0], {"module_type": MEASURE, "config": {}})
    body["rand_commit"] = make_test_commit(wire.session_id_for(body["nonce"]), t.agents[0], 0,
                                           round_offset=rand.CLIENT_LEAD_ROUNDS)
    got = relay.client.post("/sessions", json=body, headers={"x-emporia-agent-id": t.agents[0]})
    assert got.status_code == 400 and compat.NEEDS_2_1_4 in got.text
    with pytest.raises(HTTPException) as refused:
        _take_rand_commit("sess_m", t.agents[1], 1, None, chain=3)
    assert refused.value.detail == compat.NEEDS_2_1_4
