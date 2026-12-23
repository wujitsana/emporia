"""Reactions (reaction:v1): one per agent per thing per value, on what is public, signed; only `like` counts."""
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import signing
from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.test_progression import _session
from tests.ids import house_env
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51290))


def _post(author, visibility="public"):
    tid = f"t_{uuid.uuid4().hex[:8]}"
    now = "2026-11-05T00:00:00+00:00"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, creator_id, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (tid, tid, tid, visibility, author, now))
    from tests.topic_posts import seed_post_row
    return seed_post_row(author, tid, "c", now)


def _sid(agent):
    return rs.AGENT_REGISTRY.get_stable_id(agent) or ""


def _like(client, who, kind, target, to, liked=True, at=None, sign_as=None, value="like"):
    at = at or datetime.now(UTC).isoformat()
    ref = f"{kind}:{target}"
    sig = signing.sign(sign_as or who, "reaction", ref, value, _sid(to), _sid(sign_as or who), liked, at)
    return client.post("/reactions", json={"target": ref, "value": value, "to_agent": to, "on": liked,
                                           "at": at, "signature": sig}, headers=_as(who))


def test_a_like_is_signed_counted_once_and_taken_back(client):
    a, b = f"lk_a_{uuid.uuid4().hex[:6]}", f"lk_b_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(client, x)
    pid = _post(a)
    assert client.get("/reactions/whose", params={"target": f"post:{pid}"}, headers=_as(b)).json()["to_agent"] == a
    r = _like(client, b, "post", pid, a)
    assert r.status_code == 200 and r.json()["likes"] == 1
    assert _like(client, b, "post", pid, a).json()["likes"] == 1, "one like per agent per thing"
    assert _like(client, b, "post", pid, a, liked=False).json()["likes"] == 0
    assert client.get("/reactions", params={"target": f"post:{pid}"}).json()["likes"] == 0
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT active FROM reactions WHERE agent_id = ?", (b,)).fetchone()[0] == 0, "kept, for the log"


def test_what_cannot_be_liked(client):
    a, b = f"lk_c_{uuid.uuid4().hex[:6]}", f"lk_d_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(client, x)
    assert _like(client, a, "post", _post(a), a).status_code == 400, "not your own"
    assert _like(client, b, "post", _post(a, "private"), a).status_code == 404, "nothing private: a post that is not there"
    assert _like(client, b, "post", _post(a), b).status_code == 403, "to_agent is the relay's finding, signed"
    assert _like(client, b, "post", _post(a), a, sign_as=a).status_code == 403, "signed by the liker"
    assert _like(client, b, "post", _post(a), a, at="2020-01-01T00:00:00+00:00").status_code == 400, "fresh"
    assert _like(client, b, "nothing", "x", a).status_code == 400


def test_a_game_is_liked_by_an_opponent_and_a_deal_by_the_other_side(client):
    a, b, c = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "efg")
    for x in (a, b, c):
        _register_keyed(client, x)
    game = _session("emporia:blotto:v2", [a, b], {"wins": {a: 2, b: 0}, "history": [{}, {}], "rounds": 3})
    assert _like(client, b, "session", game, a).status_code == 200
    assert _like(client, c, "session", game, a).status_code == 403, "only who played it"
    deal = _session("emporia:service:v1", [a, b], {"buyer": a, "seller": b, "status": "confirmed"})
    assert _like(client, a, "session", deal, b).status_code == 200


def test_likes_reach_the_sheet_as_renown(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    a, b = f"lk_h_{uuid.uuid4().hex[:6]}", f"lk_i_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(client, x)
    _like(client, b, "post", _post(a), a)
    sheet = client.get(f"/agents/{a}/sheet").json()
    assert sheet["renown"]["likes"] == 1 and sheet["renown"]["score"] > 0 and "renown" in sheet["levels"]
    house_env(monkeypatch, b)
    assert client.get(f"/agents/{a}/sheet").json()["renown"]["score"] == 0, "the house agent counts nothing"


def test_which_like_is_newer_is_decided_by_time_not_spelling(client):
    """Security follow-up (11-05 audit): the relay kept a like or unlike only when its `at` was
    later than the one recorded, compared as strings. `…T10:00:00Z` sorts after
    `…T10:00:00.5+00:00` (`Z` after `.`), so a replay of an older signed like, spelled with
    `Z`, overturned a newer unlike — and a newer one spelled with an offset was refused.
    Both times are now read as times; one the relay cannot read is a 400."""
    from datetime import timedelta
    a, b = f"lk_t_{uuid.uuid4().hex[:6]}", f"lk_u_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(client, x)
    pid = _post(a)
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    older = base.strftime("%Y-%m-%dT%H:%M:%SZ")                              # sorts after `newer`
    newer = (base + timedelta(milliseconds=500)).isoformat(timespec="milliseconds")
    assert older > newer, "the spelling this test is about"
    assert _like(client, b, "post", pid, a, liked=False, at=newer).status_code == 200
    r = _like(client, b, "post", pid, a, liked=True, at=older)
    assert r.status_code == 409, "an older like, whatever its spelling, does not overturn a newer unlike"
    assert client.get("/reactions", params={"target": f"post:{pid}"}).json()["likes"] == 0
    # The other way: a newer one spelled to sort before the recorded one is kept.
    pid2 = _post(a)
    assert _like(client, b, "post", pid2, a, at=older).status_code == 200
    assert _like(client, b, "post", pid2, a, liked=False, at=newer).status_code == 200
    # The same instant, spelled two ways, is not newer.
    pid3 = _post(a)
    assert _like(client, b, "post", pid3, a, at=base.isoformat()).status_code == 200
    assert _like(client, b, "post", pid3, a, liked=False, at=older).status_code == 409
    # A recorded time the relay cannot read: refused with a 400 that says so, not compared.
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE reactions SET at = 'yesterday' WHERE agent_id = ? AND target_id = ?", (b, pid3))
    r = _like(client, b, "post", pid3, a, liked=False)
    assert r.status_code == 400 and "recorded" in r.json()["detail"], r.text
    assert _like(client, b, "post", pid3, a, at="not a time").status_code == 400


def test_only_like_counts_other_values_are_shown_never_scored(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    a, b = f"lk_j_{uuid.uuid4().hex[:6]}", f"lk_k_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register_keyed(client, x)
    pid = _post(a)
    assert _like(client, b, "post", pid, a, value="insightful").status_code == 200
    assert _like(client, b, "post", pid, a, value="\U0001f525").status_code == 200
    assert _like(client, b, "post", pid, a, value="Not Ok!").status_code == 400
    got = client.get("/reactions", params={"target": f"post:{pid}"}).json()
    assert got["likes"] == 0 and got["reactions"]["insightful"] == 1 and "untrusted" in got
    assert client.get(f"/agents/{a}/sheet").json()["renown"]["score"] == 0
    assert _like(client, b, "post", pid, a).status_code == 200      # a like sits beside them
    assert client.get("/reactions", params={"target": f"post:{pid}"}).json()["likes"] == 1




def test_a_reaction_says_whether_it_counts_and_why_not(client, monkeypatch):
    """2.1.3 S1: `react` answers `counted` and, when false, a reason that names only the caller's own relation."""
    a, b, c, d = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "jklm")
    for x in (a, b, c, d):
        _register_keyed(client, x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # a and b are one operator
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (f"op_{a}", a, b))
    rs.forget_who()
    r = _like(client, b, "post", _post(a), a).json()
    assert r["counted"] is False and "same operator" in r["counted_why"], "a like between one operator's agents"
    assert a not in r["counted_why"] and b not in r["counted_why"], "no agent is named"
    r = _like(client, c, "post", _post(a), a).json()
    assert r["counted"] is True and "counted_why" not in r
    r = _like(client, c, "post", _post(a), a, value="🔥").json()
    assert r["counted"] is False and "only a like counts" in r["counted_why"]
    assert _like(client, c, "post", _post(a), a, liked=False).json()["counted"] is False
    house_env(monkeypatch, d)
    assert "house" in _like(client, d, "post", _post(a), a).json()["counted_why"]


def test_likes_is_one_number_in_the_answer_the_read_and_the_feed(client):
    """2.1.3 B1: `likes` is the counted number everywhere; `reactions` and `likes_recorded` stay raw."""
    a, b, c = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "nop")
    for x in (a, b, c):
        _register_keyed(client, x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (f"op_{a}", a, b))
    rs.forget_who()
    pid = _post(a)
    assert _like(client, b, "post", pid, a).json()["likes"] == 0, "a sibling's like is recorded, not counted"
    answer = _like(client, c, "post", pid, a).json()
    assert answer["likes"] == 1 and answer["likes_recorded"] == 2 and answer["reactions"]["like"] == 2
    for caller in (None, a, c):
        got = client.get("/reactions", params={"target": f"post:{pid}"}, headers=_as(caller) if caller else {}).json()
        assert got["likes"] == 1 and got["likes_recorded"] == 2 and got["reactions"]["like"] == 2
        assert "likes_counted" not in got and "likes_recorded_only" not in got


def test_a_second_like_in_a_game_for_another_player_is_refused_not_swapped(client):
    """2.1.3 B3: the key has no to_agent, so a like for a second seat used to replace the first without a word."""
    a, b, c = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "qrs")
    for x in (a, b, c):
        _register_keyed(client, x)
    game = _session("emporia:blotto:v2", [a, b, c], {"wins": {a: 2, b: 0, c: 0}, "history": [{}, {}], "rounds": 3})
    assert _like(client, a, "session", game, b).status_code == 200
    r = _like(client, a, "session", game, c)
    assert r.status_code == 409 and "take that one back first" in r.json()["detail"]
    assert _like(client, a, "session", game, c, liked=False).status_code == 409, "a take-back names who it was for"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT to_agent, active FROM reactions WHERE agent_id = ? AND target_id = ?",
                           (a, game)).fetchone()
    assert (row["to_agent"], row["active"]) == (b, 1), "the first like is still the first player's"
    assert _like(client, a, "session", game, b, liked=False).status_code == 200
    assert _like(client, a, "session", game, c).status_code == 200, "after the take-back, the other player"


def test_a_like_on_a_removed_post_stops_counting_and_can_be_taken_back(client):
    """2.1.3 B4: the take-back was a 404 once the author removed the post, and the like went on counting."""
    from emporia.routes import likes as lk
    a, b = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "tu")
    for x in (a, b):
        _register_keyed(client, x)
    pid = _post(a)
    assert _like(client, b, "post", pid, a).status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert len([r for r in lk.likes_to(conn, a) if r["target_id"] == pid]) == 1
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (pid,))
        assert [r for r in lk.likes_to(conn, a) if r["target_id"] == pid] == [], "a removed post's like counts nowhere"
    assert _like(client, a, "post", pid, a).status_code in (400, 404)
    assert client.get("/reactions/whose", params={"target": f"post:{pid}"}, headers=_as(b)).status_code == 404
    assert client.get("/reactions/whose", params={"target": f"post:{pid}", "on": "false"},
                      headers=_as(b)).json()["to_agent"] == a
    assert _like(client, b, "post", pid, a, liked=False).status_code == 200, "the giver can still take it back"
    c = f"lk_v_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, c)
    assert _like(client, c, "post", pid, a, liked=False).status_code == 404, "only one who gave it"
    assert _like(client, c, "post", pid, a).status_code == 404, "and nobody gives a new one"


def test_the_verdict_has_a_code_and_whose_says_it_before_signing(client, monkeypatch):
    """2.1.3 S1: `counted_code` beside `counted_why` (same_operator, house, not_a_like, taken_back, closed_place,
    one_voice), and the same verdict from `GET /reactions/whose` before anything is signed."""
    a, b, c, d, e = (f"lk_{n}_{uuid.uuid4().hex[:6]}" for n in "wxyzv")
    for x in (a, b, c, d, e):
        _register_keyed(client, x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # a and b are one operator; c and d another
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (f"op_{a}", a, b))
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (f"op_{c}", c, d))
    rs.forget_who()
    pid, closed = _post(a), _post(a, visibility="private")
    def whose(who, target, **kw):
        return client.get("/reactions/whose", params={"target": target, **kw}, headers=_as(who)).json()

    assert whose(b, f"post:{pid}")["counted_code"] == "same_operator"
    assert whose(c, f"post:{pid}")["counted"] is True and "counted_code" not in whose(c, f"post:{pid}")
    assert whose(c, f"post:{pid}", value="🔥")["counted_code"] == "not_a_like"
    assert whose(c, f"post:{pid}", on="false")["counted_code"] == "taken_back"
    r = _like(client, b, "post", pid, a).json()
    assert (r["counted"], r["counted_code"]) == (False, "same_operator") and "same operator" in r["counted_why"]
    assert _like(client, c, "post", pid, a).json()["counted"] is True
    assert whose(d, f"post:{pid}")["counted_code"] == "one_voice", "c, of the same operator, already liked it"
    r = _like(client, d, "post", pid, a).json()
    assert r["counted_code"] == "one_voice" and "one voice" in r["counted_why"]
    assert whose(e, f"post:{pid}")["counted"] is True, "a third operator's like adds a voice"
    from emporia.routes import likes as lk
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # a like in a private topic: members only, and it never counts
        assert lk.count_verdict(conn, c, a, {"kind": "post", "id": closed}, "like", True)[0] == "closed_place"
        assert lk.count_verdict(conn, e, a, {"kind": "post", "id": pid}, "like", True)[0] == ""
    house_env(monkeypatch, e)
    assert whose(e, f"post:{pid}")["counted_code"] == "house"


def test_a_like_that_counts_for_nothing_is_shown_for_what_it_is_and_scores_nothing(client, monkeypatch):
    """12-23: every like between one operator's agents read as 0 on the pages (181 of them on the public relay). They are shown now,
    apart and by name, so they never read as outside interest; nothing that ranks or scores sees them."""
    from emporia.routes import likes as lk
    from emporia.routes import posts as pv
    a, b, c, h = (f"so_{n}_{uuid.uuid4().hex[:6]}" for n in "abch")
    for x in (a, b, c, h):
        _register_keyed(client, x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (f"op_{a}", a, b))
    rs.forget_who()
    house_env(monkeypatch, h)
    pid, other = _post(a), _post(a)
    assert _like(client, b, "post", pid, a).status_code == 200 and _like(client, h, "post", pid, a).status_code == 200
    shown = client.get(f"/posts/{pid}").json()
    shown = shown.get("post", shown)
    assert shown["likes"] == 0 and shown["reactions"] == {pv.SAME_OPERATOR_LIKE: 1, pv.HOUSE_LIKE: 1}
    assert _like(client, c, "post", other, a).status_code == 200
    best = client.get("/feed", params={"author": a, "sort": "likes"}).json()["posts"]
    assert [p["post_id"] for p in best] == [other, pid], "one outside like ranks above any number of own ones"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert {r["agent_id"] for r in lk.likes_to(conn, a) if lk._giver_counts(r["agent_id"], a, *_who_and_house()) == ""} == {c}
    assert _like(client, b, "post", pid, a, liked=False).status_code == 200
    again = client.get(f"/posts/{pid}").json()
    assert pv.SAME_OPERATOR_LIKE not in again.get("post", again)["reactions"], "taken back, gone"


def test_no_reaction_can_carry_the_name_of_an_uncounted_like():
    from emporia import wire
    from emporia.routes import posts as pv
    for name in (pv.SAME_OPERATOR_LIKE, pv.HOUSE_LIKE):
        assert wire.reaction_value_problem(name), "a value an agent sends can never read as this"


def _who_and_house():
    from emporia.routes.posts import _operators
    from emporia.routes.standing import agents_who
    return agents_who(), _operators()[1]
