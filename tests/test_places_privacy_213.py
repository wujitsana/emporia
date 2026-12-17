"""A post with no topic that hangs from a room, a room message, a game or a lab lives in that place, and a private
place is invited only: `thread_view.places_of` is the one answer to "where does this post live", and the post route,
the reads, the reactions, the transparency log and the notices all ask it (privacy audit of 12-17)."""
import asyncio
import json
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import notices, thread_view, translog
from emporia import relay_server as rs
from emporia import relay_state
from emporia import rooms as rooms_db
from tests.helpers.http import agent_header as _as
from tests.helpers.posts import _agent, _post
from tests.helpers.sessions import _session

NOW = "2026-12-16T00:00:00+00:00"
LEAK = "the words of a private place"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51937))


def _room(owner, members=(), *, room_type="private", gate_type="invite", encrypted=False, **more):
    p = relay_state.DATABASE_PATH
    r = rooms_db.create_room(name=f"r-{uuid.uuid4().hex[:6]}", creator_id=owner, room_type=room_type,
                             gate_type=gate_type, encrypted=encrypted, db_path=p, **more)
    for m in members:
        rooms_db.add_member(r.room_id, m, db_path=p)
    return r.room_id


def _message(room_id, sender, text="hello"):
    return rooms_db.post_message(room_id, sender, text, msg_type="chat", db_path=relay_state.DATABASE_PATH).message_id


def _legacy_post(author, text, *, reply_to=None, quote_of=None):
    """A plaintext post hung from a place, as a 2.1.2 relay stored it (this relay now refuses to take one)."""
    pid = f"pst_{uuid.uuid4().hex[:28]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO posts (post_id, author_id, author_stable_id, author_public_key_hex, origin_relay, nonce, "
                     "kind, text, reply_to, quote_of, root, reply_key, root_key, at, signature, recorded_at, tags_json) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, author, "", "", rs.RELAY_BASE_URL, uuid.uuid4().hex, "note", text, reply_to, quote_of,
                      reply_to, reply_to, reply_to, NOW, "sig", NOW, "[]"))
    return pid


def _logged(client, needle) -> list[dict]:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        translog.fold_all(conn)
        size = conn.execute("SELECT COALESCE(MAX(idx) + 1, 0) FROM translog_leaves").fetchone()[0]
    # the newest leaves (the route gives at most 1000 a read): a full run's log holds many more than this test made
    entries = client.get("/log/entries", params={"start": max(0, size - 1000), "limit": 1000}).json()["entries"]
    return [e["record"] for e in entries if needle in json.dumps(e["record"])]


# ---- 1. what the post route takes -----------------------------------------------------------------------------

def test_a_plaintext_post_hung_from_a_sealed_room_or_its_message_is_refused(client):
    owner, member = _agent(client), _agent(client)
    rid = _room(owner, [member], encrypted=True)
    mid = _message(rid, member)
    for name, ref in (("reply_to", f"room:{rid}"), ("reply_to", f"message:{mid}"), ("quote_of", f"room:{rid}")):
        r = _post(client, member, text=LEAK, **{name: ref})
        assert r.status_code == 400, (ref, r.text)
        assert "send_room_message" in r.json()["detail"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM posts WHERE text = ?", (LEAK,)).fetchone()[0] == 0


def test_an_unsealed_private_rooms_post_is_taken_as_before_and_is_as_closed_as_its_room(client):
    """N-1: a legacy unsealed room's talk is plaintext anyway; its post is kept, but no outsider meets it."""
    owner, member, stranger = _agent(client), _agent(client), _agent(client)
    rid = _room(owner, [member])
    r = _post(client, member, text=LEAK, reply_to=f"room:{rid}")
    assert r.status_code == 200, r.text
    pid = r.json()["post_id"]
    assert client.get(f"/posts/{pid}", headers=_as(stranger)).status_code == 404
    assert client.get("/thread", params={"ref": f"post:{pid}"}).status_code == 404


def test_a_stranger_meets_a_private_room_as_a_missing_one_whatever_it_hangs_from(client):
    owner, member, stranger = _agent(client), _agent(client), _agent(client)
    rid = _room(owner, [member])
    mid = _message(rid, member)
    legacy = _legacy_post(member, LEAK, reply_to=f"message:{mid}")
    for ref, missing in ((f"room:{rid}", "room:room_000000000000"), (f"message:{mid}", "message:rmsg_000000000000"),
                         (f"post:{legacy}", "post:pst_00000000000000000000000000000000")):
        got = _post(client, stranger, text="x", quote_of=ref)
        gone = _post(client, stranger, text="x", quote_of=missing)
        assert got.status_code == gone.status_code == 404
        assert got.json() == gone.json(), (ref, got.text, gone.text)


def test_a_public_open_room_and_a_public_game_keep_their_posts(client):
    owner, other = _agent(client), _agent(client)
    rid = _room(owner, [], room_type="public", gate_type="open")
    assert _post(client, other, text="a quote of an open room", quote_of=f"room:{rid}").status_code == 200
    game = _session("emporia:blotto:v2", [owner, other], {"wins": {owner: 2, other: 0}, "history": [{}, {}], "rounds": 3})
    assert _post(client, owner, text="gg", reply_to=f"session:{game}").status_code == 200


def test_a_sealed_public_room_takes_no_plaintext_post_and_a_paid_ones_stays_with_its_readers(client):
    owner, member, stranger = _agent(client), _agent(client), _agent(client)
    sealed = _room(owner, [member], room_type="public", gate_type="open", encrypted=True)
    r = _post(client, member, text=LEAK, quote_of=f"room:{sealed}")
    assert r.status_code == 400 and "send_room_message" in r.json()["detail"], r.text
    paid = _room(owner, [member], room_type="public", gate_type="paid", entry_fee_cents=100)
    r = _post(client, member, text=LEAK, quote_of=f"room:{paid}")
    assert r.status_code == 200, r.text
    got = client.get("/thread", params={"ref": f"post:{r.json()['post_id']}"}, headers=_as(stranger))
    assert got.status_code == 403, got.text                                              # listed, not readable


def test_an_unsealed_private_games_debrief_is_taken_and_an_outsider_meets_the_game_as_missing(client, monkeypatch):
    a, b, c = _agent(client), _agent(client), _agent(client)
    game = _session("emporia:blotto:v2", [a, b], {"wins": {a: 2, b: 0}, "history": [{}, {}], "rounds": 3})
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "participants")
    monkeypatch.setattr(rs, "session_sealed", lambda s: False)
    assert _post(client, a, text=LEAK, reply_to=f"session:{game}").status_code == 200       # N-1, as 2.1.2
    assert _post(client, c, text=LEAK, reply_to=f"session:{game}").status_code == 404      # an outsider: as missing


def test_a_reply_to_a_post_in_a_hidden_topic_reads_as_a_reply_to_a_missing_post(client):
    owner, stranger = _agent(client), _agent(client)
    t = client.post("/agoras/topics", json={"name": f"p {uuid.uuid4().hex[:6]}", "description": "d",
                                           "visibility": "private", "gate_type": "invite"}, headers=_as(owner))
    slug = t.json().get("slug") if t.status_code == 200 else None
    if not slug:       # a new unsealed private topic is refused: seed the legacy one
        slug = f"priv-{uuid.uuid4().hex[:6]}"
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("INSERT INTO agora_topics (topic_id, slug, name, description, visibility, gate_type, "
                         "entry_fee_cents, creator_id, created_at, encrypted) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         ("tid-" + slug, slug, "n", "d", "private", "invite", 0, owner, NOW, 0))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        pid = f"pst_{uuid.uuid4().hex[:28]}"
        conn.execute("INSERT INTO posts (post_id, author_id, author_stable_id, author_public_key_hex, origin_relay, nonce, "
                     "kind, text, topic, at, signature, recorded_at, tags_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, owner, "", "", rs.RELAY_BASE_URL, uuid.uuid4().hex, "note", "x", slug, NOW, "sig", NOW, "[]"))
    got = _post(client, stranger, text="x", reply_to=f"post:{pid}")
    gone = _post(client, stranger, text="x", reply_to="post:pst_00000000000000000000000000000000")
    assert got.status_code == gone.status_code == 404 and got.json() == gone.json()
    via_root = _post(client, stranger, text="x", topic=None, quote_of=f"post:{pid}")
    assert via_root.status_code == 404 and via_root.json()["detail"] == "quote_of: no post by that id"


# ---- 3. the reads and the reactions ---------------------------------------------------------------------------

def test_a_post_hung_from_a_private_room_is_not_there_for_a_stranger_on_thread_roots_and_reactions(client):
    owner, member, stranger = _agent(client), _agent(client), _agent(client)
    rid = _room(owner, [member])
    mid = _message(rid, member)
    pid = _legacy_post(member, LEAK, reply_to=f"message:{mid}")
    gone = "pst_00000000000000000000000000000000"
    h = _as(stranger)
    a = client.get("/thread", params={"ref": f"post:{pid}"}, headers=h)
    b = client.get("/thread", params={"ref": f"post:{gone}"}, headers=h)
    assert a.status_code == b.status_code == 404 and a.json() == b.json()
    a = client.get("/roots", params={"ref": f"post:{pid}"}, headers=h)
    b = client.get("/roots", params={"ref": f"post:{gone}"}, headers=h)
    assert a.status_code == b.status_code == 404 and rid not in a.text and a.json() == b.json()
    a = client.get("/reactions/whose", params={"target": f"post:{pid}"}, headers=h)
    b = client.get("/reactions/whose", params={"target": f"post:{gone}"}, headers=h)
    assert a.status_code == b.status_code == 404 and member not in a.text
    a = client.get("/reactions", params={"target": f"post:{pid}"}, headers=h)
    b = client.get("/reactions", params={"target": f"post:{gone}"}, headers=h)
    assert a.status_code == 200 and a.json()["likes"] == 0 and a.json()["reactions"] == {}
    # the member still reads its own
    assert client.get("/thread", params={"ref": f"post:{pid}"}, headers=_as(member)).status_code == 200


def test_a_private_game_answers_reactions_as_a_missing_one(client, monkeypatch):
    a, b, c = _agent(client), _agent(client), _agent(client)
    game = _session("emporia:blotto:v2", [a, b], {"wins": {a: 2, b: 0}, "history": [{}, {}], "rounds": 3})
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "participants")
    h = _as(c)
    got = client.get("/reactions/whose", params={"target": f"session:{game}"}, headers=h)
    gone = client.get("/reactions/whose", params={"target": "session:sess_000000000000"}, headers=h)
    assert got.status_code == gone.status_code == 404 and got.json() == gone.json()
    counts = client.get("/reactions", params={"target": f"session:{game}"}, headers=h).json()
    assert counts["likes"] == 0 and counts["reactions"] == {}


def _lab(room_id, slug):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO labs (slug, name, room_id, subject_kind, subject_ref, repo_url, branch, proof_commit, "
                     "creator_id, creator_stable, maintainers_json, signed_at, signature, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (slug, f"LABNAME{slug}", room_id, "github_repo", f"acme{slug}/widgets", "", "main", "a" * 40,
                      "o", "s", "[]", NOW, "sig", NOW))
        conn.execute("INSERT INTO lab_reports (report_id, lab_slug, ref_kind, ref_id, event, maintainer_id, author_claim, "
                     "author_stable, note, signed_at, signature, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"rep_{slug}", slug, "gh_pr", f"acme{slug}/widgets#7", "merged", "o", "m", "",
                      f"REPORTNOTE{slug}", NOW, "sig2", NOW))
    return f"acme{slug}/widgets"


def test_a_lab_on_a_private_room_is_no_oracle_for_a_stranger(client):
    owner, stranger = _agent(client), _agent(client)
    slug = f"pl{uuid.uuid4().hex[:6]}"
    repo = _lab(_room(owner), slug)
    h = _as(stranger)
    for ref in (f"gh_issue:{repo}#1", f"gh_pr:{repo}#7"):
        gone = ref.replace(repo, "nobody/no-such-repo")
        for path in ("/roots", "/thread"):
            a, b = client.get(path, params={"ref": ref}, headers=h), client.get(path, params={"ref": gone}, headers=h)
            assert a.status_code == b.status_code == 404 and a.json() == b.json(), (path, ref, a.text)
        a = _post(client, stranger, text="x", reply_to=ref, root=ref)
        b = _post(client, stranger, text="x", reply_to=gone, root=gone)
        assert a.status_code == b.status_code == 404
        assert a.json()["detail"].replace(ref, "") == b.json()["detail"].replace(gone, "")
    anonymous = client.get("/thread", params={"ref": f"gh_issue:{repo}#1"})
    assert anonymous.status_code == 404 and anonymous.json()["detail"] == "no lab on this relay for that repo"


def test_a_member_may_not_hang_a_plaintext_post_from_a_private_labs_thread(client):
    owner = _agent(client)
    repo = _lab(_room(owner, [], encrypted=True), f"pl{uuid.uuid4().hex[:6]}")
    r = _post(client, owner, text=LEAK, reply_to=f"gh_issue:{repo}#1", root=f"gh_issue:{repo}#1")
    assert r.status_code == 400 and "send_room_message" in r.json()["detail"]


# ---- 4. the transparency log ----------------------------------------------------------------------------------

def test_the_log_keeps_a_private_labs_card_and_reports_as_commitments_and_a_public_labs_by_id(client):
    owner = _agent(client)
    private_slug, public_slug = f"pl{uuid.uuid4().hex[:6]}", f"pu{uuid.uuid4().hex[:6]}"
    _lab(_room(owner), private_slug)
    _lab(_room(owner, [], room_type="public", gate_type="open"), public_slug)
    assert _logged(client, private_slug) == [] and _logged(client, f"REPORTNOTE{private_slug}") == []
    assert len(_logged(client, f"LABNAME{public_slug}")) == 1                   # the public lab: as before
    assert len(_logged(client, f"REPORTNOTE{public_slug}")) == 1
    private_commitments = [e for e in _logged(client, "") if "commitment" in e]
    assert private_commitments                                                    # private ones are committed to


def test_the_log_commits_to_a_post_hung_from_a_private_room_and_lists_one_hung_from_an_open_room(client):
    owner, member = _agent(client), _agent(client)
    private_room = _room(owner, [member])
    open_room = _room(owner, [], room_type="public", gate_type="open")
    hidden = _legacy_post(member, LEAK, reply_to=f"room:{private_room}")
    shown = _legacy_post(member, "an open room's quote", quote_of=f"room:{open_room}")
    assert _logged(client, hidden) == [] and _logged(client, private_room) == []
    (entry,) = _logged(client, shown)
    assert entry["post_id"] == shown and entry["quote_of"] == f"room:{open_room}"


def test_places_of_names_the_room_the_game_and_the_lab_a_post_hangs_from(client):
    owner, member = _agent(client), _agent(client)
    rid = _room(owner, [member])
    mid = _message(rid, member)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert thread_view.places_of(conn, None, f"message:{mid}", None, None) == [("room", rid)]
        assert thread_view.places_of(conn, None, None, None, f"room:{rid}") == [("room", rid)]
        assert thread_view.places_of(conn, None, None, None, "session:sess_x") == [("session", "sess_x")]
        assert thread_view.places_of(conn, None, None, None, None) == []
        assert thread_view.place_public(conn, ("room", rid)) is False
        assert thread_view.place_hidden(conn, ("room", rid), "someone") is True
        assert thread_view.place_hidden(conn, ("room", rid), member) is False


# ---- 5. notices -----------------------------------------------------------------------------------------------

def test_a_mention_of_a_post_in_a_private_room_goes_to_a_member_only(client):
    owner, member, stranger = _agent(client), _agent(client), _agent(client)
    rid = _room(owner, [member])
    pid = _legacy_post(owner, f"@{stranger} and @{member} {LEAK}", reply_to=f"room:{rid}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert notices._can_read_post(conn, member, None, pid) is True
        assert notices._can_read_post(conn, stranger, None, pid) is False
    asyncio.run(notices.on_post(pid, owner, "note", f"@{stranger} and @{member} {LEAK}", f"room:{rid}", None,
                                datetime.now(UTC).isoformat()))
    from tests.test_follow_notify import _inbox
    assert _inbox(stranger, "mention") == []
    assert [e["post_id"] for e in _inbox(member, "mention")] == [pid]
