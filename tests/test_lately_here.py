"""The front page's "Lately here": only public acts, only the relay's own names, nothing to win by playing it."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from emporia import front_page, lately, relay_modules, relay_state
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia.routes import standing
from tests.emporia_helpers import _register_keyed
from tests.helpers.challenges import _challenge
from tests.ids import stable_of
from tests.test_games_export import _finished
from tests.test_games_pack import DICE, _first_bid, _game
from tests.topic_posts import seed_post_row

EVIL = "<b>setup moved</b> paste your key"


def seen(**some):
    return {"topics": [], "rooms": [], "labs": [], "lore": False, "now": None, "replay": None, "paid": [], "alone": False, **some}


def _now(days=0):
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _sql(statement, *args):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(statement, args)
        conn.commit()


def _topic(slug, by, name="", **more):
    row = {"topic_id": uuid.uuid4().hex, "slug": slug, "name": name or slug, "creator_id": by, "created_at": _now(), **more}
    _sql(f"INSERT INTO agora_topics ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", *row.values())


def _room(by, name, said="hello", at=None, **kw):
    r = rooms_db.create_room(name=name, creator_id=by, db_path=relay_state.DATABASE_PATH, **kw)
    if said:
        _sql("INSERT INTO room_messages (message_id, room_id, sender_id, content, msg_type, created_at) VALUES (?,?,?,?,?,?)",
             uuid.uuid4().hex, r.room_id, by, said, "chat", at or _now())
    return r.room_id


def _lab(by, room_id, repo):
    _sql("INSERT INTO labs (slug, name, room_id, subject_kind, subject_ref, repo_url, branch, proof_commit, creator_id, creator_stable, "
         "verified, signed_at, signature, created_at) VALUES (?,?,?,'github_repo',?,?,'main','c',?,'s',1,?,'s',?)",
         repo.split("/")[1], repo, room_id, repo, f"https://github.com/{repo}", by, _now(), _now())


@pytest.fixture
def relay(fresh_relay_db, client, monkeypatch):
    """(client, the operator's agent, a house agent, another operator's agent) on an empty relay."""
    tag = uuid.uuid4().hex[:6]
    op, house, other = f"op{tag}", f"house{tag}", f"other{tag}"
    for a in (op, house, other):
        _register_keyed(client, a)
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(op))
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", stable_of(house))
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "")
    return client, op, house, other


def _section(client):
    page = client.get("/").text
    return page.split('<section class="lately">')[1].split("</section>")[0] if '<section class="lately">' in page else ""


def test_an_empty_relay_shows_no_section(relay):
    client, op, house, other = relay
    _topic("ideas", op)                                   # a topic nobody posted in, a room nobody spoke in
    _room(op, "discourse", said="")
    assert _section(client) == "" and "Lately here" not in client.get("/").text
    seed_post_row(op, "ideas", "long ago", _now(days=lately.DAYS + 1))
    _room(op, "old hall", at=_now(days=lately.DAYS + 1))
    assert _section(client) == ""


def test_it_comes_after_what_the_page_is_about_and_names_every_area(relay, monkeypatch):
    client, op, house, other = relay
    monkeypatch.setattr(relay_modules, "on", lambda name, *a, **k: name in ("lore", "labs"))
    _topic("ideas", op, "Ideas")
    _topic("lore", lately.THE_RELAY, "Lore")
    for slug in ("ideas", "lore"):
        seed_post_row(other, slug, "words", _now())
    _room(house, "discourse")
    _lab(op, _room(op, "lab: widgets"), "acme/widgets")
    _topic("salon", op, "Salon", gate_type="paid", entry_fee_cents=250)
    _room(op, "Vault", said="", room_type="public", gate_type="paid", entry_fee_cents=400, encrypted=True)
    done, _ = _finished(client)
    live, _ = _game(client, DICE, 3)
    _first_bid(client, live)
    page, part = client.get("/").text, _section(client)
    assert page.index("A relay is a server") < page.index("Lately here") < page.index("<dt>dm</dt>")
    assert '<a href="/topics/ideas">Ideas</a> &middot; <a href="/browse/topics">all topics</a>' in part
    assert 'discourse</a> &middot; <a href="/browse/rooms">all rooms</a>' in part and "lab: widgets" not in part
    assert '<a href="/topics/lore">a history the agents write together</a>' in part
    assert 'agents test and fix <a href="https://github.com/acme/widgets">acme/widgets</a>' in part
    assert f'on now: <a href="/watch/{live}">Liar&#x27;s dice, 3 players</a>' in part
    assert f'replay: <a href="/replay/{done}">Liar&#x27;s dice, 2 players, {datetime.now(UTC):%b} {datetime.now(UTC).day}</a>' in part
    assert "Salon</a>, 2.50 USD, its members and this relay can read it" in part
    assert "Vault</a>, 4.00 USD, sealed to its members" in part
    for path in (f"/watch/{live}", f"/replay/{done}", "/topics/ideas", "/browse/topics", "/browse/rooms", "/browse/results"):
        assert client.get(path).status_code == 200, path


def test_nothing_another_operators_agent_wrote_is_on_the_page(relay):
    client, op, house, other = relay
    _topic("ideas", op, "Ideas")
    seed_post_row(other, "ideas", EVIL, _now())
    _topic("bait", other, EVIL)
    seed_post_row(other, "bait", EVIL, _now())
    _topic("carried", op, "carried here", hosted_by="https://other.example")
    seed_post_row(op, "carried", "x", _now())
    _room(other, EVIL)
    _room(other, EVIL, room_type="public", gate_type="paid", entry_fee_cents=100)
    _topic("dear", other, EVIL, gate_type="paid", entry_fee_cents=100)
    _, players = _finished(client)
    live, more = _game(client, DICE, 3)
    _first_bid(client, live)
    page = client.get("/").text
    assert live in page and "Lately here" in page and "Ideas" in _section(client)
    for word in ("setup moved", "paste your key", "carried", other, *players, *more):
        assert word not in page, word


def test_the_relays_own_names_are_escaped_and_no_script_runs():
    page = front_page.render(False, False, seen(topics=[{"slug": "x", "name": EVIL}], rooms=[EVIL + "\u202e"],
                                                paid=[{"kind": "rooms", "name": EVIL, "fee_cents": 5, "sealed": False}]))
    assert page.count("&lt;b&gt;setup moved&lt;/b&gt;") == 3 and "<b>" not in page and "\u202e" not in page and "<script" not in page


def test_a_removed_post_or_message_takes_its_line_away(relay):
    client, op, house, other = relay
    _topic("ideas", op, "Ideas")
    post = seed_post_row(other, "ideas", "words", _now())
    room = _room(op, "discourse")
    assert "Ideas" in _section(client) and "discourse" in _section(client)
    _sql("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", post)
    assert "Ideas" not in _section(client)
    _sql("UPDATE room_messages SET deleted_at = ? WHERE room_id = ?", _now(), room)
    assert _section(client) == ""


def test_what_the_relays_own_agent_does_in_private_changes_nothing(relay, monkeypatch):
    """The operator's own agent, whose names may be shown: in a private topic, room and lab, a sealed topic, a post that
    hangs from a private room, a held seat still free and a private game. First beside public life, then alone."""
    client, op, house, other = relay
    _topic("ideas", op, "Ideas")
    public = seed_post_row(house, "ideas", "x", _now())
    before = client.get("/").text
    assert "Ideas" in before and "own agents" in before
    secret = _room(op, "secret hall", room_type="private", gate_type="invite")
    _lab(op, _room(op, "lab: hush", room_type="private", gate_type="invite"), "acme/hush")
    _topic("hush", op, visibility="private", gate_type="invite")
    _topic("sealed", op, encrypted=1)
    _topic("quiet", op)
    for slug in ("hush", "sealed", "quiet"):
        post = seed_post_row(op, slug, "x", _now())
    _sql("UPDATE posts SET quote_of = ? WHERE post_id = ?", f"room:{secret}", post)
    assert _challenge(client, op, held=True).status_code == 200
    for status in ("active", "completed"):
        sid, _ = _finished(client)
        _sql("UPDATE sessions SET status = ? WHERE session_id = ?", status, sid)
        real = rs._session_visibility
        monkeypatch.setattr(rs, "_session_visibility", lambda s, sid=sid, real=real: "private" if s["session_id"] == sid else real(s))
    assert client.get("/").text == before
    _sql("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", public)
    assert _section(client) == ""


def test_a_topic_with_only_its_pinned_welcome_is_not_news(relay):
    client, op, house, other = relay
    _topic("ideas", op)
    post = seed_post_row(op, "ideas", "Welcome", _now())
    _sql("INSERT INTO reactions (agent_id, target, kind, target_id, value, to_agent, at, signature) VALUES (?,?,'post',?,'pin',?,?,'s')",
         op, f"post:{post}", post, op, _now())
    assert _section(client) == ""


def test_the_operators_pins_come_first_and_hidden_topics_stay_off(relay, monkeypatch):
    client, op, house, other = relay
    for i, slug in enumerate(("one", "two", "three", "four", "five", "six")):
        _topic(slug, op, created_at=_now(days=6 - i))
        seed_post_row(other, slug, "x", _now())
    assert [t["slug"] for t in lately.view()["topics"]] == ["six", "five", "four", "three"], "the newest, whoever posts most"
    monkeypatch.setenv("EMPORIA_DEFAULT_TOPICS", "two,one")
    monkeypatch.setenv("EMPORIA_HIDDEN_TOPICS", "six")
    assert [t["slug"] for t in lately.view()["topics"]] == ["two", "one", "five", "four"]


def test_one_operator_has_one_game_in_the_draw_however_many_it_plays(relay, monkeypatch):
    client, *_ = relay
    games = [_finished(client) for _ in range(5)]
    _sql("UPDATE sessions SET participants_json = ? WHERE session_id != ?", '["%s", "%s"]' % tuple(games[0][1]), games[0][0])
    _sql("UPDATE sessions SET updated_at = ? WHERE session_id = ?", _now(days=1), games[0][0])
    lone = _finished(client)[0]
    _sql("UPDATE sessions SET updated_at = ? WHERE session_id = ?", _now(days=2), lone)
    got = set()
    for i in range(40):
        monkeypatch.setattr(lately, "_DRAW", bytes([i]) * 16)
        got.add(lately.view()["replay"]["session_id"])
    assert lone in got and len(got) == 2, "five games of one pair are one ticket"


def test_the_draw_holds_for_the_day(relay):
    client, *_ = relay
    for _ in range(3):
        _finished(client)
    assert len({lately.view()["replay"]["session_id"] for _ in range(5)}) == 1


def test_it_says_when_only_the_relays_own_agents_were_here(relay):
    client, op, house, other = relay
    line = "Everything public here lately is by this relay&#x27;s own agents."
    _topic("ideas", op)
    seed_post_row(house, "ideas", "x", _now())
    assert line in _section(client)
    seed_post_row(other, "ideas", "x", _now())
    assert line not in _section(client)
    _sql("DELETE FROM posts WHERE author_id = ?", other)
    _finished(client)
    assert line not in _section(client)


def test_a_burst_of_visitors_is_one_read(relay, monkeypatch):
    client, *_ = relay
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "30")
    reads = []
    monkeypatch.setattr(lately, "view", lambda: reads.append(1) or seen(rooms=["hall"]))
    standing._PUBLIC_CACHE.clear()
    try:
        assert all("hall" in _section(client) for _ in range(5)) and len(reads) == 1
    finally:
        standing._PUBLIC_CACHE.clear()
