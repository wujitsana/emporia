"""`GET /watch/{session_id}`: a public game under way, read-only, followed live; the one public view it polls.

What a stranger may see of a game is `public_records` (the one filter): a game that is public and not sealed; a sealed
move without its content; every key of `HIDDEN_KEYS` emptied. The page is a shell (`public_page`, the shell the replay page
shares) whose script polls `GET /watch/{id}/feed`. A private, sealed or unknown game is one bare 404, as is every id on a
closed relay. A finished game's feed says so and points at its replay page.
"""
import base64
import hashlib
import json
import re
from pathlib import Path

from conftest import RAND_SECRETS

from emporia import public_page, public_records, relay_state, replay_page, watch_page
from emporia import relay_server as rs
from tests.test_games_export import DICE, _finished
from tests.test_games_pack import _game, _first_bid

ROOT = Path(__file__).resolve().parents[1]
GONE = {"detail": "Not Found"}


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


def _policy(r) -> dict[str, str]:
    return {p.split()[0]: " ".join(p.split()[1:]) for p in r.headers["content-security-policy"].split(";") if p.strip()}


def _live(client):
    sid, agents = _game(client, DICE, 3)
    _first_bid(client, sid)
    assert rs.load_session(sid)["status"] == "active"
    return sid, agents


# ---- a public game under way is shown ----------------------------------------------------------------------------------

def test_an_active_public_game_is_served_as_a_page_and_a_public_view(client):
    sid, agents = _live(client)
    page = client.get(f"/watch/{sid}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert page.text == watch_page.render(sid, session=rs.load_session(sid))
    feed = client.get(f"/watch/{sid}/feed")
    assert feed.status_code == 200 and feed.headers["content-type"].startswith("application/json")
    view = feed.json()
    assert view["format"] == public_records.FORMAT and view["live"] is True and view["finished"] is False
    assert view["session"]["participants"] == agents and view["session"]["status"] == "active"
    assert view["replay"] is None and any(a["action_type"] == "bid" for a in view["actions"])
    assert view["turn"] in agents
    assert feed.headers["cache-control"] == "public, max-age=3", "short: a page polls every few seconds"


def test_no_secret_or_nonce_of_a_game_under_way_is_in_the_page_or_the_view(client):
    sid, agents = _live(client)
    secrets = [str(x) for a in agents for x in RAND_SECRETS[(sid, a)]]
    assert secrets
    body = client.get(f"/watch/{sid}").text + client.get(f"/watch/{sid}/feed").text
    for secret in secrets:
        assert secret not in body, "a secret or a nonce the players hold is never in a public page"


def test_the_public_view_is_what_an_anonymous_session_read_shows_and_no_wider(client):
    """The view is built from the two anonymous session reads: nothing in it that a stranger could not read there."""
    sid, _ = _live(client)
    view = client.get(f"/watch/{sid}/feed").json()
    session = client.get(f"/sessions/{sid}").json()
    assert set(view["session"]) <= set(session) | {"config"}
    assert set(view["session"]) <= set(public_records.SESSION_FIELDS) | {"config"}
    assert [a["action_id"] for a in view["actions"]] == [a["action_id"] for a in client.get(f"/sessions/{sid}/actions").json()["actions"]]
    assert "creation" not in view["session"] and "current_keys" not in view["session"] and "payment_rules" not in view["session"]


# ---- the one filter ------------------------------------------------------------------------------------------------------

def test_a_sealed_move_keeps_no_content_and_a_hidden_key_is_emptied():
    commit = {"action_id": "a1", "agent_id": "x", "action_type": "commit", "created_at": "t",
              "payload": {"commitment": "c" * 64, "move": [5, 5, 5], "called": True, "epoch": 2, "nonce": "n"}, "result": {"success": True}}
    got = public_records.action_view(commit)
    assert got["payload"] == {"called": True, "epoch": 2}, "a sealed move is a sealed move: no hash, no move"
    reveal = {"action_id": "a2", "agent_id": "x", "action_type": "reveal", "created_at": "t",
              "payload": {"move": [1, 2], "s": "secretvalue", "nonce": "n0", "deep": {"signature": "sig", "keep": 1}},
              "result": {"success": True, "new_state": {"secret": "zz", "board": [1]}}}
    out = public_records.action_view(reveal)
    assert out["payload"] == {"move": [1, 2], "s": "", "nonce": "", "deep": {"signature": "", "keep": 1}}
    assert out["result"]["new_state"] == {"secret": "", "board": [1]}
    assert "s" in out["payload"], "the key stays, so a board still sees that a secret was revealed"
    assert reveal["payload"]["s"] == "secretvalue", "a copy: the argument is not changed"


def test_the_hidden_keys_are_the_arenas_hidden_keys():
    """The dashboard's Arena never draws these (dashboard/src/replay/timeline.ts); the relay empties the same."""
    ts = (ROOT / "dashboard" / "src" / "replay" / "timeline.ts").read_text()
    keys = re.search(r"const HIDDEN_KEYS = new Set\(\[(.*?)\]\)", ts).group(1)
    assert set(re.findall(r'"([^"]+)"', keys)) == set(public_records.HIDDEN_KEYS)


def test_a_sealed_envelope_is_not_table_talk_a_page_shows():
    envelope = json.dumps({"v": 1, "alg": "x25519", "keys": {"a": "b"}, "ct": "zz"})
    got = public_records.talk_view([{"message_id": "m1", "agent_id": "a", "content": envelope},
                                    {"message_id": "m2", "agent_id": "a", "content": "hello", "step": 1}])
    assert [m["message_id"] for m in got] == ["m2"]


def test_the_filter_has_one_home():
    """No second copy of what is hidden or of who may see a game: the public pages, the export and the page shell go
    through `public_records` and `public_page` (tests/test_single_source.py keeps the names to one definition each)."""
    import inspect

    from emporia.routes import games_export, replay, watch
    for module in (replay, watch):
        src = inspect.getsource(module)
        assert "HIDDEN_KEYS" not in src and "_session_visibility" not in src and "session_sealed" not in src
        assert "hashlib" not in src and "Content-Security-Policy" not in src, "the shell is public_page's"
    assert "public_records.is_public" in inspect.getsource(games_export.line_of)
    assert "public_records.finished_session" in inspect.getsource(games_export.public_line)


# ---- what is never served: one bare 404 for all of it -----------------------------------------------------------------

def test_a_private_sealed_or_unknown_game_is_a_bare_404_everywhere(fresh_relay_db, client, monkeypatch):
    public, _ = _live(client)
    private, _ = _live(client)
    sealed, _ = _live(client)
    real, real_sealed = rs._session_visibility, rs.session_sealed
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "participants" if s["session_id"] == private else real(s))
    monkeypatch.setattr(rs, "session_sealed", lambda s: s["session_id"] == sealed or real_sealed(s))
    assert client.get(f"/watch/{public}").status_code == 200 and client.get(f"/watch/{public}/feed").status_code == 200
    ids = (private, sealed, "sess_nosuchgame", "x" * 300, "..%2f..%2fhealth")
    answers = [client.get(f"/watch/{x}{tail}") for x in ids for tail in ("", "/feed")]
    for x, r in zip([x for x in ids for _ in range(2)], answers, strict=True):
        assert r.status_code == 404 and r.json() == GONE, r.text
        assert "sha256" not in r.headers.get("content-security-policy", "")
        if "%2f" not in x:      # a path that is no route at all gets the framework's own 404: same body, no header
            assert "no-store" in r.headers["cache-control"]
    assert len({r.text for r in answers}) == 1, "nothing says which kind of no it is"


def test_a_closed_relay_serves_no_watch_page_and_a_read_only_one_does(client, monkeypatch):
    sid, _ = _live(client)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "read-only")
    assert client.get(f"/watch/{sid}").status_code == 200 and client.get(f"/watch/{sid}/feed").status_code == 200
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    for path in (f"/watch/{sid}", f"/watch/{sid}/feed", "/replay-assets/boards.js"):
        r = client.get(path)
        assert r.status_code == 404 and r.json() == GONE, path


def test_it_is_a_read_and_nothing_else(client):
    sid, _ = _live(client)
    for path in (f"/watch/{sid}", f"/watch/{sid}/feed", "/replay-assets/boards.js"):
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path).status_code == 405, (method, path)
    from tests.emporia_helpers import _all_app_routes
    routes = {(r.path, tuple(sorted(r.methods - {"HEAD"}))) for r in _all_app_routes()
              if getattr(r, "path", "").startswith(("/watch", "/replay-assets"))}
    assert routes == {("/watch/{session_id}", ("GET",)), ("/watch/{session_id}/feed", ("GET",)),
                      ("/replay-assets/boards.js", ("GET",))}


# ---- the headers: every script and style by hash --------------------------------------------------------------------------

def test_the_policy_names_every_inline_part_and_the_served_bundle_by_hash(client):
    sid, _ = _live(client)
    r = client.get(f"/watch/{sid}")
    policy = _policy(r)
    styles = re.findall(r"<style>(.*?)</style>", r.text, re.S)
    scripts = re.findall(r"<script>(.*?)</script>", r.text, re.S)
    assert len(styles) == 3 and len(scripts) == 1
    bundle = client.get("/replay-assets/boards.js")
    assert bundle.status_code == 200 and bundle.headers["content-type"].startswith("text/javascript")
    sri = "sha256-" + base64.b64encode(hashlib.sha256(bundle.content).digest()).decode()
    assert set(policy["script-src"].split()) == {_sha(s) for s in scripts} | {f"'{sri}'"}
    assert set(policy["style-src"].split()) == {_sha(s) for s in styles}
    assert f'<script src="/replay-assets/boards.js" integrity="{sri}"></script>' in r.text
    assert policy["default-src"] == "'none'" and policy["connect-src"] == "'self'", "the page asks its own relay, nothing else"
    for directive in ("img-src", "frame-ancestors", "base-uri", "form-action", "object-src"):
        assert policy[directive] == "'none'", directive
    assert policy["font-src"] == "data:", "the wordmark's face, inlined"
    assert "unsafe" not in r.headers["content-security-policy"] and "http" not in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "set-cookie" not in r.headers
    markup = re.sub(r"<(script|style)\b.*?</\1>", "", r.text, flags=re.S)
    assert not re.search(r"\sstyle\s*=", markup) and not re.search(r"\son[a-z]+\s*=", markup)


def test_the_page_is_revalidated_by_its_hash(client):
    sid, _ = _live(client)
    r = client.get(f"/watch/{sid}")
    tag = r.headers["etag"]
    assert tag == '"' + hashlib.sha256(r.content).hexdigest() + '"'
    assert client.get(f"/watch/{sid}", headers={"if-none-match": tag}).status_code == 304


def test_the_page_script_sets_text_and_never_markup():
    js = (ROOT / "src" / "emporia" / "replay_files" / "watch.js").read_text()
    for never in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "method:", "POST"):
        assert never not in js, never
    assert "/watch/" in js and "/feed" in js


# ---- a finished game points to its replay ------------------------------------------------------------------------------

def test_a_finished_game_says_so_and_points_to_its_replay_page(client):
    sid, _ = _finished(client)
    view = client.get(f"/watch/{sid}/feed").json()
    assert view["live"] is False and view["finished"] is True and view["replay"] == f"/replay/{sid}"
    assert view["turn"] is None and view["clock"] is None
    assert client.get(f"/replay/{sid}").status_code == 200
    gone_over = client.get(f"/watch/{sid}", follow_redirects=False)
    assert (gone_over.status_code, gone_over.headers["location"]) == (302, f"/replay/{sid}")


# ---- the relay says it has the page, lists the games, and the docs say it --------------------------------------------------

def test_health_says_the_relay_serves_watch_pages(client):
    assert client.get("/health").json()["watch_pages"] is True


def test_the_front_page_links_a_public_game_under_way_and_the_list_of_all(client):
    sid, _ = _live(client)
    from emporia.routes import standing
    standing._PUBLIC_CACHE.clear()
    page = client.get("/").text
    assert 'on now: <a href="/watch/' in page and 'href="/browse/games"' in page      # one, drawn (tests/test_lately_here.py)
    assert f'<a href="/watch/{sid}">' in client.get("/browse/games").text and "read-only live page for each public game under way" in page


def test_the_previous_release_has_no_such_route_or_flag():
    routes = (ROOT / "tests" / "fixtures" / "api_v2.1.2" / "routes.json").read_text()
    assert "/watch" not in routes and "watch_pages" not in routes and "/replay-assets" not in routes


def test_the_shell_is_shared_with_the_replay_page():
    """One shell: the policy is built in one place, and the replay route answers through `public_page`."""
    import inspect

    from emporia.routes import replay
    assert public_page.policy is replay_page.policy
    assert "public_page.answer" in inspect.getsource(replay) and "public_page.gone" in inspect.getsource(replay)
    assert replay_page.header_policy(board=True) == replay_page.policy(("check.js", "view.js", "boards-mount.js"), boards=True,
                                                                        branded=True)


def test_only_a_game_that_began_as_a_held_seat_names_a_next_step(client, monkeypatch):
    from emporia.routes.replay import NEXT_STEP
    sid, _ = _finished(client)
    assert NEXT_STEP not in client.get(f"/replay/{sid}").text
    cfg = {**rs.load_session(sid)["config"], "challenge": {"kind": "held", "expires_at": "2026-12-28T00:00:00+00:00"}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET config_json = ? WHERE session_id = ?", (json.dumps(cfg), sid))
    monkeypatch.setenv("EMPORIA_PUBLIC_CACHE_SECONDS", "0")
    assert NEXT_STEP in client.get(f"/replay/{sid}").text
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "read-only")
    assert NEXT_STEP not in client.get(f"/replay/{sid}").text
