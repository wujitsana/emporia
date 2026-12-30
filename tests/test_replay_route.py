"""`GET /replay/{session_id}`: the one page a relay serves beside its front page: a finished PUBLIC game, read-only.

The page is `replay_page.render` of the game's open record (the line `GET /games/export` gives an anonymous reader, by
the same read: `routes.games_export.public_line`). Anything else is a bare 404: a running game, a private or sealed one,
an id the relay does not hold, a closed relay. No sign-in, no cookie, no write, no key; nothing on the page is fetched.
It is not the dashboard: that runs next to an agent's keys (docs/local-console.md).
"""
import asyncio
import base64
import hashlib
import html
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emporia import identity
from emporia import relay_server as rs
from emporia import replay_page
from emporia.relay_server import app
from tests.test_games_export import DICE, _finished
from tests.test_games_pack import _act, _first_bid, _game, _order, _reveal
from tests.export_since import unique_since

ROOT = Path(__file__).resolve().parents[1]
GONE = {"detail": "Not Found"}
HOSTILE_TALK = '</script><script>alert(1)</script><img src=x onerror=alert(2)>'
HOSTILE_NAME = '"><img src=x onerror=alert(3)>'


def _exported(client, sid):
    lines = [json.loads(x) for x in client.get("/games/export", params={"module": DICE, "limit": 200,
                                                                     "since": unique_since()}).text.splitlines()]
    return next(x for x in lines if x["session_id"] == sid)


def _inline(page: str, tag: str) -> list[str]:
    """The text of each inline `<style>` or bare `<script>` element: what a browser hashes for the content policy."""
    return re.findall(rf"<{tag}>(.*?)</{tag}>", page, re.S)


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


def _policy(r) -> dict[str, str]:
    return {part.split()[0]: " ".join(part.split()[1:]) for part in r.headers["content-security-policy"].split(";")
            if part.strip()}


# ---- what is served ---------------------------------------------------------------------------------------------

def test_a_finished_public_game_is_served_as_the_one_renderers_page(client):
    sid, agents = _finished(client)
    r = client.get(f"/replay/{sid}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    line = _exported(client, sid)
    from emporia import public_records
    board = asyncio.run(public_records.live_view(sid))
    assert board is not None
    assert r.text == replay_page.render(line, relay_host=rs._own_host(), board=board, relay_url=rs.RELAY_BASE_URL), "the page is the one renderer's, of the export line and the public view"
    assert replay_page.render(line, relay_host=rs._own_host()) != r.text and "boards.js" not in replay_page.render(line)
    for a in agents:
        assert a in r.text


def test_a_shared_link_says_who_played_and_how_it_ended(client, monkeypatch):
    sid, agents = _finished(client)
    monkeypatch.setattr(rs, "RELAY_BASE_URL", "https://relay.example")
    from emporia.routes import standing
    standing._PUBLIC_CACHE.clear()
    page = client.get(f"/replay/{sid}").text
    facts = replay_page.facts(_exported(client, sid))
    title, about = replay_page.preview_words(facts)
    assert title.startswith("Liar's dice: ") and all(a in title and a in about for a in agents)
    assert about.startswith("A finished game of Liar's dice.") and (not facts["winner"] or f"{facts['winner']} won." in about)
    for tag in (f'<meta property="og:title" content="{html.escape(title, quote=True)}">',
                f'<meta property="og:description" content="{html.escape(about, quote=True)}">',
                f'<meta property="og:url" content="https://relay.example/replay/{sid}">',
                '<meta property="og:image" content="https://relay.example/social-preview.png">',
                '<meta name="twitter:card" content="summary_large_image">'):
        assert tag in page, tag
    assert "og:" not in replay_page.render(_exported(client, sid)), "a file `emporia card` writes has no preview"


def test_the_page_is_built_from_the_read_the_export_makes():
    """One read, never a wider one: the route asks `games_export.public_line`, which is `line_of` (the export's own
    rule) over the same rows the export lists."""
    import inspect

    from emporia.routes import games_export, replay
    src = inspect.getsource(replay)
    assert "public_line(" in src and "SELECT" not in src and "load_session" not in src
    assert "live_view(" in src, "the board's data is the public view, the one filter"
    read = inspect.getsource(games_export.public_line)
    assert "line_of(" in read and "public_records.finished_session(" in read
    from emporia import public_records
    rule = inspect.getsource(public_records.finished_session)
    assert "game_module_types()" in rule and "status = 'completed'" in rule and "is_public(" in rule


def test_a_practice_game_is_served_and_says_practice(client, monkeypatch):
    """A practice game is a public record labeled practice, as on the card."""
    sid, _ = _finished(client)
    from emporia.routes import games_export
    real = games_export.line_of
    monkeypatch.setattr(games_export, "line_of",
                        lambda s: (lambda x: x and {**x, "config": {**x["config"], "practice": True}})(real(s)))
    r = client.get(f"/replay/{sid}")
    assert r.status_code == 200 and f'<span class="tag">{replay_page.PRACTICE}</span>' in r.text
    assert replay_page.PRACTICE_NOTE in r.text


# ---- what is never served: one bare 404 for all of it -----------------------------------------------------------------

def test_a_running_private_sealed_or_unknown_game_is_a_bare_404(fresh_relay_db, client, monkeypatch):
    public, _ = _finished(client)
    private, _ = _finished(client)
    sealed, _ = _finished(client)
    live, _ = _game(client, DICE, 3)
    _first_bid(client, live)
    real, real_sealed = rs._session_visibility, rs.session_sealed
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "participants" if s["session_id"] == private else real(s))
    monkeypatch.setattr(rs, "session_sealed", lambda s: s["session_id"] == sealed or real_sealed(s))
    assert client.get(f"/replay/{public}").status_code == 200
    answers = [client.get(f"/replay/{x}") for x in (private, sealed, live, "sess_nosuchgame", "x" * 300, "..%2f..%2fhealth")]
    for r in answers:
        assert r.status_code == 404 and r.json() == GONE, r.text
        assert "content-security-policy" not in r.headers or "sha256" not in r.headers["content-security-policy"]
    assert len({r.text for r in answers}) == 1, "nothing says which kind of no it is"


def test_a_closed_relay_serves_no_replay_and_a_read_only_one_does(client, monkeypatch):
    sid, _ = _finished(client)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "read-only")
    assert client.get(f"/replay/{sid}").status_code == 200, "as /games/export: a read-only relay shows what is public"
    assert client.get("/games/export").status_code == 200
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    assert client.get("/games/export").status_code == 403
    r = client.get(f"/replay/{sid}")
    assert r.status_code == 404 and r.json() == GONE, "members only: no page, and no word on why"


def test_a_sign_in_changes_nothing(client, monkeypatch):
    """No sign-in: a member's token on a closed relay still gets no page (the page is for a reader with no key)."""
    from tests.emporia_helpers import bearer_for
    sid, agents = _finished(client)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    monkeypatch.setenv("EMPORIA_RELAY_MEMBERS", identity.get_public_key_hex(agents[0]))
    r = client.get(f"/replay/{sid}", headers=bearer_for(client, agents[0]))
    assert r.status_code == 404 and r.json() == GONE


# ---- the headers -------------------------------------------------------------------------------------------------------

def test_the_content_policy_allows_only_the_pages_own_inline_parts_by_hash_and_no_network(client):
    sid, _ = _finished(client)
    r = client.get(f"/replay/{sid}")
    policy = _policy(r)
    styles, scripts = _inline(r.text, "style"), _inline(r.text, "script")
    assert len(styles) == 3 and len(scripts) == 3, "page.css, the look and boards.css; check.js, view.js and the board's mount"
    bundle = client.get("/replay-assets/boards.js").content
    sri = "sha256-" + base64.b64encode(hashlib.sha256(bundle).digest()).decode()
    assert f'<script src="/replay-assets/boards.js" integrity="{sri}"></script>' in r.text
    assert policy["default-src"] == "'none'"
    assert set(policy["script-src"].split()) == {_sha(s) for s in scripts} | {f"'{sri}'"}
    assert set(policy["style-src"].split()) == {_sha(s) for s in styles}
    assert "unsafe" not in r.headers["content-security-policy"] and "http" not in r.headers["content-security-policy"]
    for directive in ("connect-src", "img-src", "frame-ancestors", "base-uri", "form-action", "object-src"):
        assert policy[directive] == "'none'", directive
    assert policy["font-src"] == "data:", "the wordmark's font, inlined: no font is fetched"


def test_the_page_needs_no_inline_style_attribute_or_handler(client):
    """A policy of hashes runs no `style=` attribute and no `on...=` handler: the page must carry none of its own."""
    sid, _ = _finished(client)
    body = client.get(f"/replay/{sid}").text
    markup = re.sub(r"<(script|style)\b.*?</\1>", "", body, flags=re.S)
    assert not re.search(r"\sstyle\s*=", markup) and not re.search(r"\son[a-z]+\s*=", markup)
    assert "setAttribute(\"style\"" not in body and "innerHTML" not in body and "eval(" not in body


def test_the_other_headers_are_strict_and_the_answer_sets_no_cookie(client):
    sid, _ = _finished(client)
    r = client.get(f"/replay/{sid}", headers={"cookie": "emporia_session=abc"})
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert "set-cookie" not in r.headers


def test_the_answer_is_cached_for_a_while_and_revalidated_by_its_hash(client):
    """A finished record changes rarely, not never (a deleted table talk line, a key rotation, a kept lapse): a short
    public cache and an ETag of the page, answered 304 when it still matches."""
    sid, _ = _finished(client)
    r = client.get(f"/replay/{sid}")
    assert r.headers["cache-control"] == "public, max-age=300"
    tag = r.headers["etag"]
    assert tag == '"' + hashlib.sha256(r.content).hexdigest() + '"'
    again = client.get(f"/replay/{sid}", headers={"if-none-match": tag})
    assert again.status_code == 304 and not again.content
    assert client.get(f"/replay/{sid}", headers={"if-none-match": '"other"'}).status_code == 200
    assert "no-store" in client.get("/replay/sess_nosuchgame").headers.get("cache-control", "no-store")


def test_it_is_a_read_and_nothing_else(client):
    sid, _ = _finished(client)
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)(f"/replay/{sid}").status_code == 405
    from tests.emporia_helpers import _all_app_routes
    paths = {r.path for r in _all_app_routes() if getattr(r, "path", "").startswith("/replay")}
    assert paths == {"/replay/{session_id}", "/replay-assets/boards.js"}, "the page and its one bundle"


def test_it_is_rate_limited_as_every_anonymous_read(monkeypatch):
    """The per-address read budget (`_check_rate_limit`, the relay's one middleware) covers it: no budget of its own."""
    sid, _ = _finished(TestClient(app, client=("127.0.0.1", 51290)))
    far = TestClient(app, client=("203.0.113.77", 51291))
    monkeypatch.setitem(rs._RATE_LIMITS, "default", (2, 60.0))
    try:
        assert [far.get(f"/replay/{sid}").status_code for _ in range(3)] == [200, 200, 429]
    finally:
        for key in [k for k in rs._RATE_WINDOWS if k[0].startswith("203.0.113.")]:
            rs._RATE_WINDOWS.pop(key, None)


# ---- hostile words -------------------------------------------------------------------------------------------------------

def test_hostile_table_talk_and_a_hostile_name_stay_text(client, monkeypatch):
    """Table talk is whatever a player typed; a name is checked at registration, so the hostile one is put into the
    record here, as a relay with looser names would hold it. Neither starts a tag or ends the data block."""
    sid, agents = _game(client, DICE, 2)
    order = _order(sid)
    assert _act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}, say=HOSTILE_TALK).status_code == 200
    assert _act(client, sid, order[1], "liar", say=HOSTILE_TALK).status_code == 200
    for a in agents:
        assert _reveal(client, sid, a).status_code == 200
    from emporia.routes import games_export
    real = games_export._seats

    def seats(s):
        out = real(s)
        out[0]["agent_id"] = HOSTILE_NAME
        return out
    monkeypatch.setattr(games_export, "_seats", seats)
    r = client.get(f"/replay/{sid}")
    assert r.status_code == 200
    body = r.text
    record = json.loads(re.search(r'<script type="application/json" id="record">(.*?)</script>', body, re.S).group(1))
    assert record["seats"][0]["agent_id"] == HOSTILE_NAME, "the record is carried whole"
    assert [m["content"] for m in record["table_talk"]["messages"]] == [HOSTILE_TALK, HOSTILE_TALK]
    plain = replay_page.render(_exported(client, _finished(client)[0]))
    assert body.count("<script") == plain.count("<script") + 3 and body.count("</script") == plain.count("</script") + 3, \
        "the board adds its data block, its served bundle and its mount script, nothing else"
    board_data = re.search(r'<script type="application/json" id="board-data">(.*?)</script>', body, re.S).group(1)
    assert "</script" not in board_data and "<img" not in board_data and "alert(1)</script>" not in board_data
    assert "<img" not in body and "alert(1)</script>" not in body
    assert "&quot;&gt;&lt;img src=x onerror=alert(3)&gt;" in body, "the name is escaped where the heading shows it"
    assert set(_policy(r)["script-src"].split()) == {_sha(s) for s in _inline(body, "script")} | {f"'{replay_page.boards_sri()}'"}, \
        "and the policy still names only the page's own inline scripts (and the one served bundle)"


# ---- the relay says it has the page, and says what it serves ----------------------------------------------------------------

def test_health_says_the_relay_serves_replay_pages(client):
    assert client.get("/health").json()["replay_pages"] is True


def test_the_previous_release_has_no_such_route_or_flag():
    """N-1: a 2.1.2 relay has no `/replay/...`; a client shows the link only where /health says `replay_pages`."""
    routes = (ROOT / "tests" / "fixtures" / "api_v2.1.2" / "routes.json").read_text()
    assert "/replay" not in routes and "replay_pages" not in routes


def test_the_front_page_says_exactly_what_the_relay_serves(client):
    page = client.get("/").text
    assert "The relay serves this page and JSON. Without a sign-in anyone can read a read-only replay page for each finished public game" in page
    assert "a read-only live page for each public game under way" in page
    assert "It serves no dashboard" in page and "The relay serves no dashboard" not in page


def test_a_closed_relay_serves_no_front_page(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    got = client.get("/")
    assert got.status_code != 200 and "/browse/" not in got.text and "/replay/GAME_ID" not in got.text


def test_the_console_doc_says_what_a_relay_serves():
    doc = " ".join((ROOT / "docs" / "local-console.md").read_text().split())
    assert "read-only replay page for each finished public game" in doc and "never serves a dashboard" in doc
    assert "read-only live page for each public game under way" in doc and "/watch/" in doc and "/topics/SLUG" in doc
    assert "/replay/" in doc


def test_the_page_never_asks_for_a_key_a_sign_in_or_a_write():
    import inspect

    from emporia.routes import replay
    src = inspect.getsource(replay)
    for never in ("bearer", "dashboard_agent_id", "identity", "sign(", "set_cookie", "INSERT", "UPDATE", "DELETE", "keys"):
        assert never not in src, never


def test_the_boards_bundle_is_served_static_and_the_page_degrades_without_it(client):
    """The bundle is the committed file, byte for byte (its hash is in the policy); the page's own move list and checks do
    not need it, and a file written by `emporia card` carries no board and loads nothing."""
    r = client.get("/replay-assets/boards.js")
    assert r.status_code == 200 and r.content == (ROOT / "src" / "emporia" / "replay_files" / "boards.js").read_bytes()
    assert r.headers["content-type"].startswith("text/javascript") and r.headers["x-content-type-options"] == "nosniff"
    assert "set-cookie" not in r.headers
    sid, _ = _finished(client)
    plain = replay_page.render(_exported(client, sid))
    assert "boards.js" not in plain and "board-data" not in plain and '<div id="board">' not in plain
    assert replay_page.POLICY in plain and replay_page.POLICY_BOARD not in plain
    with_board = client.get(f"/replay/{sid}").text
    assert with_board.index('<div id="board">') < with_board.index('id="here"'), "the board sits above the self-check list"
    assert replay_page.POLICY_BOARD in with_board


def test_the_board_data_is_the_public_view_and_holds_no_secret(client):
    sid, agents = _finished(client)
    body = client.get(f"/replay/{sid}").text
    data = json.loads(re.search(r'<script type="application/json" id="board-data">(.*?)</script>', body, re.S).group(1))
    assert set(data) == {"session", "actions", "talk"} and data["session"]["status"] == "completed"
    from emporia import public_records
    for a in data["actions"]:
        for key in public_records.HIDDEN_KEYS & set(a["payload"]):
            assert a["payload"][key] == "", "a revealed secret is not in the board's data"


@pytest.mark.parametrize("bad", ["", "a b", "sess_<x>", "sess_'x", "-lead", "x" * 81])
def test_an_id_that_is_no_game_id_is_refused_before_any_read(bad):
    from emporia.routes import replay
    assert replay.page_of(bad) is None
