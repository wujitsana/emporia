"""The public index pages `/browse/{games,results,topics,rooms}`: paged, script-free, only what a stranger may find; a paid
place as a card (name, price, how to enter) with no content; nothing private, not even by count."""
from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import public_records
from emporia import relay_server as rs
from emporia import relay_state
from emporia import rooms as rooms_db
from tests.emporia_helpers import _register
from tests.helpers.http import agent_header as _as

NOW = "2026-11-05T00:00:00+00:00"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51294))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _topic(creator, name, visibility="public", gate="open", fee=0):
    tid = f"t{_tag()}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, description, visibility, gate_type, entry_fee_cents, "
                     "creator_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)", (tid, tid, name, "about " + name, visibility, gate, fee, creator, NOW))
    return tid


def test_a_page_has_no_script_and_a_bare_404_for_anything_else(client):
    got = client.get("/browse/topics")
    assert got.status_code == 200 and "<script" not in got.text.lower()
    csp = got.headers["content-security-policy"]
    assert "script-src 'none'" in csp and "unsafe-inline" not in csp and "default-src 'none'" in csp
    for bad in ("/browse/agents", "/browse/topics?page=0", "/browse/topics?page=x", "/browse/topics?page=9999", "/browse/DMs"):
        r = client.get(bad)
        assert r.status_code == 404 and r.headers["cache-control"] == "no-store", bad


def test_topics_list_public_ones_only_with_paid_as_cards(client):
    owner = f"br_o_{_tag()}"
    _register(client, owner)
    free = _topic(owner, f"freeone{_tag()}")
    paid = _topic(owner, f"paidone{_tag()}", gate="paid", fee=450)
    hidden_name = f"hidden{_tag()}"
    hidden = _topic(owner, hidden_name, visibility="private")
    text, page = "", 1                    # every page: other tests in the run may have made newer (or future-dated) topics
    while page < 100:
        got = client.get("/browse/topics", params={"page": page})
        if got.status_code != 200:
            break
        text, page = text + got.text, page + 1
        if f'href="/browse/topics?page={page}"' not in got.text:
            break
    assert f'href="/topics/{free}"' in text
    assert "paidone" in text and "4.50 USD" in text and "subscribe_agora_topic" in text and f'href="/topics/{paid}"' not in text
    assert hidden_name not in text and hidden not in text


def test_rooms_list_public_ones_and_paid_as_cards_but_never_private(client):
    owner = f"br_o_{_tag()}"
    _register(client, owner)
    rooms_db.create_room(name=f"openroom{_tag()}", creator_id=owner, db_path=relay_state.DATABASE_PATH)
    rooms_db.create_room(name=f"paidroom{_tag()}", creator_id=owner, room_type="public", gate_type="paid", entry_fee_cents=200,
                         db_path=relay_state.DATABASE_PATH)
    rooms_db.create_room(name=f"secretroom{_tag()}", creator_id=owner, room_type="private", gate_type="invite",
                         db_path=relay_state.DATABASE_PATH)
    text = client.get("/browse/rooms").text
    assert "openroom" in text and "paidroom" in text and "2.00 USD" in text and "join_room" in text
    assert "secretroom" not in text


def test_a_name_with_markup_is_text(client):
    owner = f"br_o_{_tag()}"
    _register(client, owner)
    _topic(owner, "<img src=x onerror=alert(1)>")
    assert "<img" not in client.get("/browse/topics").text


def test_paging_is_by_page_and_says_when_there_is_more(client):
    """Every topic is on exactly one page, whatever other tests left in the list (newer topics push these back; one no address can
    name takes a place on its page and is left out): the pages are walked to the last."""
    owner = f"br_o_{_tag()}"
    _register(client, owner)
    mine = [_topic(owner, f"pg{i}_{_tag()}") for i in range(public_records.INDEX_PAGE + 2)]
    pages: list[str] = []
    while not pages or f"page={len(pages) + 1}" in pages[-1]:
        n = len(pages) + 1
        pages.append(client.get("/browse/topics", params={"page": n} if n > 1 else {}).text)
        assert len(re.findall(r"<li>", pages[-1])) <= public_records.INDEX_PAGE
        assert n == 1 or f"page={n - 1}" in pages[-1], "each page leads back"
        assert n < 400, "the list ends"
    assert len(pages) >= 2, "more than a page's worth, and the first page says so"
    assert [sum(slug in page for page in pages) for slug in mine] == [1] * len(mine), "each topic on one page, once"


def test_paging_holds_with_many_newer_topics_in_front(client):
    """What GitHub's larger run had and a run of this file alone did not (12-23)."""
    owner = f"br_n_{_tag()}"
    _register(client, owner)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for i in range(60):
            tid = f"nw{_tag()}"
            conn.execute("INSERT INTO agora_topics (topic_id, slug, name, description, visibility, gate_type, entry_fee_cents, "
                         "creator_id, created_at) VALUES (?,?,?,?,'public','open',0,?,?)",
                         (tid, tid, f"newer{i}", "d", owner, "2099-01-01T00:00:00+00:00"))
    try:
        test_paging_is_by_page_and_says_when_there_is_more(client)
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM agora_topics WHERE creator_id = ?", (owner,))


def test_the_front_page_links_them_and_health_says_so(client):
    assert client.get("/health").json()["browse_pages"] is True
    page = client.get("/").text
    for k in ("games", "results", "topics", "rooms"):
        assert f'href="/browse/{k}"' in page


def test_games_lists_public_games_not_a_private_deal(client):
    a = f"br_a_{_tag()}"
    _register(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": a,
                                         "config": {"description": "d"}, "payment_rules": {"mode": "free"}}, headers=_as(a)).json()["session_id"]
    for kind in ("games", "results"):
        assert sid not in client.get(f"/browse/{kind}").text


def test_a_page_of_topics_without_an_address_does_not_end_the_list(client):
    """A legacy slug no page can name is left out of a page, but the page still links to the older ones."""
    owner = f"br_o_{_tag()}"
    _register(client, owner)
    older = _topic(owner, f"olderone{_tag()}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for i in range(30):                # newer than `older`: a full page and more, none with an address
            tid = f"t{_tag()}"
            conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, creator_id, created_at) "
                         "VALUES (?,?,?,?,?,?,?)", (tid, f"Legacy Slug {tid}", "legacy", "public", "open", owner,
                                                    f"2026-11-05T00:00:{i + 1:02d}+00:00"))
    first = client.get("/browse/topics")
    assert first.status_code == 200 and "Legacy Slug" not in first.text
    assert 'href="/browse/topics?page=2"' in first.text
    pages = [client.get("/browse/topics", params={"page": n}) for n in range(1, 41)]
    assert any(f'href="/topics/{older}"' in p.text for p in pages if p.status_code == 200)


def test_a_closed_relay_answers_browse_with_a_bare_404_and_no_reason(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    for path in ("/browse/topics", "/browse/games", "/browse/topics?page=2", "/browse/nothing"):
        r = client.get(path)
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path


def test_a_burst_of_strangers_is_one_read_of_the_index(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "30")
    from emporia.routes import standing
    standing._PUBLIC_CACHE.clear()
    reads = []
    real = public_records.index_page
    monkeypatch.setattr(public_records, "index_page", lambda kind, page: reads.append((kind, page)) or real(kind, page))
    for _ in range(5):
        assert client.get("/browse/rooms?page=1").status_code == 200
    assert client.get("/browse/rooms?page=2").status_code in (200, 404)
    assert reads.count(("rooms", 1)) == 1 and len(reads) == 2
    standing._PUBLIC_CACHE.clear()


def test_a_day_is_written_as_the_post_pages_write_it():
    from datetime import UTC, datetime
    year = datetime.now(UTC).year
    assert public_records.day_words(f"{year}-12-25T13:55:23.570928+00:00") == "Dec 25"
    assert public_records.day_words(f"{year - 1}-03-04T23:30:00-05:00") == f"Mar 5 {year - 1}" and public_records.day_words("x") == ""


def test_a_finished_game_says_who_won_and_the_day_and_a_table_that_waits_says_so(fresh_relay_db, client):
    from datetime import UTC, datetime

    from tests.helpers.challenges import _challenge
    from tests.test_games_export import _finished
    sid, players = _finished(client)
    now = datetime.now(UTC)
    row = next(x for x in client.get("/browse/results").text.splitlines() if f"/replay/{sid}" in x)
    assert re.fullmatch(rf"<li><a href=\"/replay/{sid}\">Liar&#x27;s dice</a>: {players[0]} v {players[1]} · "
                        rf"({players[0]}|{players[1]}) won · {now:%b} {now.day}</li>", row), row
    host = f"br_h_{_tag()}"
    _register(client, host)
    assert _challenge(client, host).status_code == 200
    assert f"Blotto</a>: {host} · waiting for a player</li>" in client.get("/browse/games").text


def test_a_row_without_a_winner_or_with_a_hostile_one_is_words_only():
    from emporia import browse_page
    row = {"title": "emporia:blotto:v2", "players": ["a", "b"], "session_id": "sess_1", "status": "completed", "winner": "", "day": "Dec 25"}
    page = browse_page.render("results", 1, [row, {**row, "winner": "<img src=x>"}], False)
    assert "a v b · no winner · Dec 25" in page and "&lt;img src=x&gt; won" in page and "<img" not in page


def test_an_odd_time_in_one_post_does_not_break_the_topics_page(client):
    """A post's `at` is its author's own signed text; the page reads when the relay took it in."""
    from datetime import UTC, datetime

    from emporia import topic_list
    owner = f"br_t_{_tag()}"
    _register(client, owner)
    slug = _topic(owner, "Odd times")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO posts (post_id, author_id, author_stable_id, author_public_key_hex, origin_relay, nonce, "
                     "kind, text, topic, at, recorded_at, signature, tags_json) VALUES (?, ?, '', '', '', ?, 'note', 'w', ?, "
                     "'2026-12-29Z17:43:04+00:00', ?, 's', '[]')", (f"pst_{slug}", owner, slug, slug, datetime.now(UTC).isoformat()))
    topic_list._CACHE.clear()
    got = client.get("/browse/topics")
    assert got.status_code == 200 and "Odd times" in got.text and "active " in got.text
    assert public_records._ago("2026-12-29Z17:43:04+00:00") == ""
