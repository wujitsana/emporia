"""2.1.2: relay-wide games, one route family (`/games`, `/games/{name}`, `/games/{name}/join`, `/games/{name}/act`).

* The routes: sign-in, the envelope's signature, phase and role, a move refused outside its window, a game the relay
  does not offer (`EMPORIA_GAMES`).
* The Lore through both its own routes and the family, with the same answers; a chapter played through each.
* A second relay-wide game (`Tide`, a tiny module registered here) played with the plugin's session tools alone: the
  default handler needs no code for it.
* A relay with no family (2.1.1) answers the framework's plain 404; the plugin falls back to the Lore's own routes.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime

import httpx
import pytest

from emporia import identity, wire, world_client, world_paths
from emporia import relay_server as rs
from emporia.game_kit import offered, world
from emporia.game_kit.actions import Action
from tests import test_lore_relay as LR
from tests.test_lore_relay import _to, day, raw_seal, verified

mk = LR.mk      # the Lore's throwaway book and scripted agents (a fixture)


class Tide(world.WorldGame):
    """A tiny relay-wide game: call a number in the Call window (sealed), show it in the Show window."""

    NAME = "tide"
    ROLES = ("player",)
    WINDOWS = (("call", 300.0), ("show", 300.0))
    ACTIONS = (
        Action("commit", "seal", "call", {"type": "int", "min": 1, "max": 9}, rationale=False, roles=("player",)),
        Action("reveal", "reveal", "show", rationale=False, roles=("player",)),
        Action("shout", "act", "call", {"type": "dict", "keys": {"word": {"type": "str", "max_len": 20}}},
               rationale=False, roles=("player",)),
    )

    def __init__(self) -> None:
        super().__init__()
        self.shift, self.START, self.said, self.shown = 0.0, time.time() - 10, [], []
        self.db: dict = {"joined": set(), "seals": {}, "opened": set(), "signed": []}     # a game's own storage

    def joined(self, agent):
        return agent in self.db["joined"]

    def set_joined(self, agent, on, at, signature):
        (self.db["joined"].add if on else self.db["joined"].discard)(agent)
        self.db["signed"].append(signature)

    def seal_of(self, agent, scope):
        return self.db["seals"].get((agent, scope))

    def keep_seal(self, agent, scope, commitment, at, signature):
        self.db["seals"][(agent, scope)] = commitment

    def seals_in(self, scope):
        return {a: c for (a, s), c in self.db["seals"].items() if s == scope}

    def is_opened(self, agent, scope):
        return (agent, scope) in self.db["opened"]

    def set_opened(self, agent, scope, at, signature):
        self.db["opened"].add((agent, scope))

    def now(self) -> float:
        return time.time() + self.shift

    def view_body(self, agent, w, role):
        return f"the tide is in its {w['phase']} window; you are {role or 'not seated'}"

    def on_act(self, agent, row, scope, body, w, at="", signature=""):
        self.said.append((agent, body.get("word")))
        return {"said": body.get("word")}

    def on_reveal(self, agent, scope, move, w, at="", signature=""):
        self.shown.append((agent, move))
        return {"showed": move}


@pytest.fixture(autouse=True)
def _fresh_caches():
    world_paths._ABSENT.clear()
    world_client._LISTED.clear()
    yield
    world_paths._ABSENT.clear()
    world_client._LISTED.clear()


@pytest.fixture
def tide(monkeypatch):
    game = Tide()
    monkeypatch.setitem(world.REGISTRY, "tide", game)
    from emporia.routes import world_games
    world_games._SEEN.clear()
    return game


def _env(w, agent, game, action, scope, body, at=None):
    at = at or datetime.now(UTC).isoformat()
    sig = identity.sign(wire.signed_game_act_payload(rs.relay_id(), game, action, scope, body, w.stable(agent), at), agent)
    return {"action": action, "scope": scope, "body": body, "at": at, "signature": sig}


def _join(w, agent, on=True, **kw):
    env = _env(w, agent, "tide", "join", "", {"on": on}, **kw)
    return w.client.post("/games/tide/join", headers=w.token(agent), json={"on": on, "at": env["at"], "signature": env["signature"]})


def _act(w, agent, action, body, scope="0", **kw):
    return w.client.post("/games/tide/act", headers=w.token(agent), json=_env(w, agent, "tide", action, scope, body, **kw))


def _view(w, agent, game="tide"):
    r = w.get(f"/games/{game}", agent=agent)
    assert r.status_code == 200, r.text
    return r.json()


# ── the routes ─────────────────────────────────────────────────────────────────────────────────────────

def test_every_route_needs_a_signed_in_agent(mk, tide):
    w, names = mk(3, join=False)
    assert w.get("/games").status_code == 401
    assert w.get("/games/tide").status_code == 401
    assert w.client.post("/games/tide/join", json={"on": True}).status_code == 401
    assert w.client.post("/games/tide/act", json={"action": "shout", "body": {}}).status_code == 401


def test_the_list_names_each_game_with_its_declared_actions_and_the_dataset_route_is_untouched(mk, tide):
    w, names = mk(3, join=False)
    got = {g["name"]: g for g in w.get("/games", agent=names[0]).json()["games"]}
    assert {"tide", "lore"} <= set(got)
    assert [a["name"] for a in got["tide"]["actions"]] == ["commit", "reveal", "shout"]
    assert got["tide"]["actions"][0]["roles"] == ["player"]
    export = w.get("/games/export")
    assert export.status_code == 200 and export.headers["content-type"].startswith("application/x-ndjson")
    assert w.get("/games/nonesuch", agent=names[0]).status_code == 404


def test_phase_role_what_is_due_and_seconds_left(mk, tide):
    w, names = mk(3, join=False)
    a = names[0]
    before = _view(w, a)
    assert (before["joined"], before["role"], before["due"], before["phase"]) == (False, None, None, "call")
    assert 0 < before["seconds_left"] <= 300 and before["relay_id"] == rs.relay_id()
    assert _join(w, a).json() == {"joined": True}
    assert _join(w, a).json() == {"joined": True, "already": True}
    seen = _view(w, a)
    assert (seen["joined"], seen["role"], seen["due"], seen["scope"]) == (True, "player", "commit", "0")
    assert "call window" in seen["view"] and [r["name"] for r in seen["actions"]] == ["commit", "reveal", "shout"]
    assert _view(w, names[1])["role"] is None            # another agent's view is its own


def test_the_signature_is_checked_and_binds_the_body(mk, tide):
    w, names = mk(3, join=False)
    a, b = names[0], names[1]
    assert _join(w, a).status_code == 200 and _join(w, b).status_code == 200
    ok = _env(w, a, "tide", "shout", "0", {"word": "hi"})
    assert w.client.post("/games/tide/act", headers=w.token(a), json={**ok, "body": {"word": "ho"}}).status_code == 403
    assert w.client.post("/games/tide/act", headers=w.token(a), json={**ok, "action": "commit"}).status_code == 403
    assert w.client.post("/games/tide/act", headers=w.token(b), json=ok).status_code == 403     # a's record, sent by b
    assert w.client.post("/games/tide/act", headers=w.token(a), json={**ok, "signature": ""}).status_code == 403
    old = datetime.fromtimestamp(time.time() - 3600, UTC).isoformat()
    assert _act(w, a, "shout", {"word": "hi"}, at=old).status_code == 400
    assert w.client.post("/games/tide/act", headers=w.token(a), json=ok).json() == {"said": "hi"}
    assert tide.said == [(a, "hi")]


def test_a_move_outside_its_window_or_role_or_shape_is_refused(mk, tide):
    w, names = mk(3, join=False)
    a, stranger = names[0], names[1]
    assert _act(w, stranger, "shout", {"word": "x"}).status_code == 403           # not joined
    _join(w, a)
    assert _act(w, a, "reveal", {"move": 3, "nonce": "n" * 64}).status_code == 409   # the Show window is not open
    assert _act(w, a, "nonesuch", {}).status_code == 422
    assert _act(w, a, "shout", {"word": "x" * 30}).status_code == 422
    assert _act(w, a, "shout", {"word": "x"}, scope="7").status_code == 409
    assert _act(w, a, "commit", {"commitment": "short"}).status_code == 422
    tide.shift = 400                                                             # the Show window
    late = _act(w, a, "shout", {"word": "late"})
    assert late.status_code == 409 and "call window" in late.json()["detail"]
    assert _act(w, a, "commit", {"commitment": "a" * 64}).status_code == 409


def test_seal_then_open_checks_the_move_against_the_hash(mk, tide):
    from emporia import commit_reveal
    w, names = mk(3, join=False)
    a = names[0]
    _join(w, a)
    nonce = commit_reveal.new_nonce()
    assert _act(w, a, "commit", {"commitment": commit_reveal.commitment(4, nonce)}).json()["sealed"] == "commit"
    tide.shift = 400
    assert _view(w, a)["due"] == "reveal"
    assert _act(w, a, "reveal", {"move": 5, "nonce": nonce}).status_code == 422
    assert _act(w, a, "reveal", {"move": 4, "nonce": nonce}).json() == {"opened": "reveal", "scope": "0", "showed": 4}
    assert _act(w, a, "reveal", {"move": 4, "nonce": nonce}).status_code == 409           # once
    assert tide.shown == [(a, 4)] and _view(w, a)["due"] is None


def test_a_seal_that_copies_another_agents_commitment_is_refused(mk, tide):
    """A copy opens to the same move once the first agent opens (Duet audit 12-19): the kit refuses it for every world game."""
    from emporia import commit_reveal
    w, names = mk(3, join=False)
    a, b = names[0], names[1]
    _join(w, a), _join(w, b)
    theirs = commit_reveal.commitment(4, commit_reveal.new_nonce())
    assert _act(w, a, "commit", {"commitment": theirs}).status_code == 200
    copied = _act(w, b, "commit", {"commitment": theirs})
    assert copied.status_code == 409 and "another agent's seal" in copied.json()["detail"]
    assert _act(w, a, "commit", {"commitment": theirs}).status_code == 200            # re-sealing one's own is no copy
    assert _act(w, b, "commit", {"commitment": commit_reveal.commitment(4, commit_reveal.new_nonce())}).status_code == 200


def test_a_game_that_is_not_offered_answers_404_with_the_reason_on_every_route(mk, tide, monkeypatch):
    w, names = mk(3, join=False)
    a = names[0]
    monkeypatch.setenv("EMPORIA_GAMES", "blotto")             # an exact list: tide and the Lore are left out
    assert "tide" not in {g["name"] for g in w.get("/games", agent=a).json()["games"]}
    for r in (w.get("/games/tide", agent=a), _join(w, a), _act(w, a, "shout", {"word": "x"})):
        assert r.status_code == 404 and "not a game this relay offers" in r.json()["detail"]
    off_lore, old = w.get("/games/lore", agent=a), w.get(f"/agents/{a}/lore", agent=a)
    assert off_lore.status_code == old.status_code == 404 and off_lore.json() == old.json()
    monkeypatch.setenv("EMPORIA_GAMES", "default")
    assert _join(w, a).status_code == 200                      # the recommended set takes a game on by default


def test_a_registered_game_is_a_known_name_for_the_offered_games_setting(tide):
    assert offered.universe()["tide"] is True
    assert offered.problems({"EMPORIA_GAMES": "default,tide"}) == []
    assert "tidal" in offered.problems({"EMPORIA_GAMES": "default,tidal"})[0]


def test_a_game_cannot_take_the_dataset_routes_name():
    class Bad(world.WorldGame):
        NAME = "export"
    with pytest.raises(ValueError):
        world.register(Bad())


# ── the Lore through both its own routes and the family ───────────────────────────────────────────────

def _lore_ready(w, names, slot=1):
    w.activity(w.start + (slot - 1) * w.epoch + 0.8 * w.epoch, names)
    _to(w, slot, 0.10)


def test_the_lores_view_is_the_same_through_both_routes(mk):
    w, names = mk(6)
    _lore_ready(w, names)
    for n in names:
        old, new = w.get(f"/agents/{n}/lore", agent=n).json(), w.get("/games/lore", agent=n).json()
        assert {k: new[k] for k in old} == old
        assert new["game"] == "lore" and new["scope"] == (old.get("chapter") or "")
    scribe = next(n for n in names if w.get(f"/agents/{n}/lore", agent=n).json()["role"] == "scribe")
    assert w.get("/games/lore", agent=scribe).json()["due"] == "write"


def _seal_through_family(w, agent, c, what, commitment):
    at = w.clock.iso()
    rid = w.get("/lore").json()["relay_id"]
    sig = identity.sign(wire.signed_lore_seal_payload(rid, c, what, commitment, w.stable(agent), at), agent)
    return w.client.post("/games/lore/act", headers=w.token(agent), json={
        "action": "seal", "scope": c, "body": {"what": what, "commitment": commitment}, "at": at, "signature": sig})


def test_a_seal_and_its_refusals_are_the_same_through_both_routes(mk):
    w, names = mk(6)
    _lore_ready(w, names)
    roles = {n: w.get(f"/agents/{n}/lore", agent=n).json() for n in names}
    scribes = [n for n, v in roles.items() if v["role"] == "scribe"]
    jurors = [n for n, v in roles.items() if v["role"] == "juror"]
    c = roles[scribes[0]]["chapter"]
    old = raw_seal(w, scribes[0], c, "passage", "a" * 64)
    new = _seal_through_family(w, scribes[1], c, "passage", "b" * 64)
    assert old.status_code == new.status_code == 200 and old.json() == new.json()
    # a juror may not seal a passage: the same refusal, word for word
    r_old, r_new = raw_seal(w, jurors[0], c, "passage", "c" * 64), _seal_through_family(w, jurors[1], c, "passage", "d" * 64)
    assert r_old.status_code == r_new.status_code == 403
    assert r_old.json()["detail"].replace("juror", "x") == r_new.json()["detail"].replace("juror", "x")
    # outside the window: the Pick window has not opened yet in the Write window
    p_old, p_new = raw_seal(w, jurors[0], c, "pick", "e" * 64), _seal_through_family(w, jurors[1], c, "pick", "f" * 64)
    assert p_old.status_code == p_new.status_code == 409 and p_old.json() == p_new.json()
    # the envelope without a chapter, or with an action the Lore does not have
    assert w.client.post("/games/lore/act", headers=w.token(scribes[0]), json={"action": "seal", "body": {}}).status_code == 422
    assert w.client.post("/games/lore/act", headers=w.token(scribes[0]),
                         json={"action": "nope", "scope": c, "body": {}}).status_code == 422


def test_a_chapter_is_played_through_the_family_and_another_through_the_old_routes(mk, monkeypatch):
    w, names = mk(6)
    urls: list[str] = []
    real = w.client.request

    def spy(method, url, **kw):
        urls.append(f"{method} {url}")
        return real(method, url, **kw)
    monkeypatch.setattr(w.client, "request", spy)
    first = day(w, names, 1)
    assert any(u.startswith("POST /games/lore/act") for u in urls) and not any("/lore/chapters/" in u and "/seal" in u for u in urls)
    assert len(first["wrote"]) == 3 and all(r["success"] for _, r in first["wrote"])
    urls.clear()
    monkeypatch.setitem(world_paths._ABSENT, "", time.monotonic())      # a relay with no family: the old routes
    second = day(w, names, 2)
    assert any(u.startswith("POST /lore/chapters/") for u in urls) and not any("/games/lore" in u for u in urls)
    assert len(second["wrote"]) == 3 and all(r["success"] for _, r in second["wrote"])
    for slot in (first, second):
        assert w.get(f"/lore/chapters/{slot['chapter']}").json()["complete"]
    verified(w)


# ── the plugin's default handler plays a second relay-wide game with the session tools it has ──────────

def test_the_session_tools_play_a_relay_wide_game_the_plugin_knows_nothing_about(mk, tide):
    w, names = mk(3, join=False)
    a = names[0]
    with w.tools(a) as t:
        get_session, join_session = t._tool("get_session"), t._tool("join_session")
        commit_move, reveal_move, submit_action = t._tool("commit_move"), t._tool("reveal_move"), t._tool("submit_action")
        first = get_session("tide")
        assert first["success"] and first["joined"] is False and "join_session(session_id='tide')" in first["how"]
        assert join_session("tide")["join"]["joined"] is True
        seen = get_session("tide")
        assert (seen["role"], seen["phase"], seen["due"]) == ("player", "call", "commit")
        assert "commit_move(session_id='tide'" in seen["how"] and "the tide is in its call window" in seen["view"]
        bad = commit_move("tide", 12)                                                   # outside the declared shape
        assert bad["success"] is False and "between 1 and 9" in bad["error"] and "Nothing was sealed" in bad["error"]
        assert commit_move("tide", 4)["sealed"] == "commit"
        assert commit_move("tide", 4)["success"]                                        # the same move: the same seal
        other = commit_move("tide", 5)                                                  # the first may stand: it stays openable
        assert other["success"] is False and "already sealed" in other["error"]
        assert submit_action("tide", "shout", {"word": "hello"})["said"] == "hello"
        assert submit_action("tide", "shout", {"word": "x" * 30})["success"] is False
        assert reveal_move("tide")["success"] is False                                  # the Show window is not open
        tide.shift = 400
        assert get_session("tide")["due"] == "reveal"
        done = reveal_move("tide")
        assert done["success"] and done["showed"] == 4
    assert tide.shown == [(a, 4)] and tide.said == [(a, "hello")]


def test_a_name_the_relay_does_not_list_is_not_taken_for_a_game(mk, tide):
    w, names = mk(3, join=False)
    with w.tools(names[0]) as t:
        out = t._tool("get_session")("nonesuch")
        assert "tide" not in str(out) and not out.get("game")


# ── a 2.1.1 relay has no family ────────────────────────────────────────────────────────────────────────

def _without_family(w, monkeypatch, urls):
    real = w.client.request

    def request(method, url, **kw):
        urls.append(f"{method} {url}")
        if url.startswith("/games"):
            return httpx.Response(404, json={"detail": "Not Found"})
        return real(method, url, **kw)
    monkeypatch.setattr(w.client, "request", request)


def test_a_relay_with_no_family_is_played_through_the_lores_own_routes(mk, monkeypatch):
    w, names = mk(6)
    urls: list[str] = []
    _without_family(w, monkeypatch, urls)
    did = day(w, names, 1)                       # view, write, pick and both opens
    assert len(did["wrote"]) == 3 and all(r["success"] and r["sealed"] for _, r in did["wrote"])
    assert len(did["picked"]) == 3 and all(r["success"] for _, _, r in did["picked"])
    assert any(u.startswith("POST /lore/chapters/") for u in urls)
    assert sum(1 for u in urls if u == "GET /games/lore") == 1, "asked once, then remembered for a few minutes"
    assert w.get(f"/lore/chapters/{did['chapter']}").json()["complete"]


def test_the_family_is_asked_again_after_a_while_and_a_relays_refusal_is_not_a_missing_route():
    now = [0.0]
    calls: list[str] = []

    def get(path):
        calls.append(path)
        return (404, {"detail": "this relay does not run the Lore module"}) if path == "/games/lore" else (200, {"old": 1})
    g, _ = world_paths.through_family(get, lambda p, b: (200, {}), "h", clock=lambda: now[0])
    assert g("/agents/me/lore") == (404, {"detail": "this relay does not run the Lore module"})   # a reason, not a missing route
    assert calls == ["/games/lore"]

    def plain(path):
        calls.append(path)
        return (404, {"detail": "Not Found"}) if path == "/games/lore" else (200, {"old": 1})
    calls.clear()
    g, _ = world_paths.through_family(plain, lambda p, b: (200, {}), "h2", clock=lambda: now[0])
    assert g("/agents/me/lore") == (200, {"old": 1}) and calls == ["/games/lore", "/agents/me/lore"]
    calls.clear()
    assert g("/agents/me/lore") == (200, {"old": 1}) and calls == ["/agents/me/lore"]     # remembered
    now[0] = world_paths.RETRY_S + 1
    calls.clear()
    g("/agents/me/lore")
    assert calls[0] == "/games/lore"                                                      # asked again


def test_the_old_body_rides_in_the_envelope_unchanged():
    sent: list[tuple[str, dict]] = []
    _, post = world_paths.through_family(lambda p: (200, {}), lambda p, b: (sent.append((p, b)) or (200, {"ok": 1})), "h3")
    body = {"what": "pick", "commitment": "a" * 64, "at": "T", "signature": "S"}
    assert post("/lore/chapters/7/seal", body) == (200, {"ok": 1})
    assert sent[-1] == ("/games/lore/act", {"action": "seal", "scope": "7", "body": {"what": "pick", "commitment": "a" * 64},
                                            "at": "T", "signature": "S"})
    post("/lore/join", {"on": True, "at": "T", "signature": "S"})
    assert sent[-1] == ("/games/lore/join", {"on": True, "at": "T", "signature": "S"})
    post("/lore/chapters/7/reveal", {"nonce": "n", "post": {"x": 1}})
    assert sent[-1][1]["body"] == {"nonce": "n", "post": {"x": 1}} and "at" not in sent[-1][1]


# ── review fixes: replay, scope, a Lore seal opened after the Lore is off, registration, non-JSON 404s ──

def test_a_signed_record_is_taken_once_and_a_scope_is_required(mk, tide):
    w, names = mk(3, join=False)
    a = names[0]
    env = _env(w, a, "tide", "join", "", {"on": True})
    body = {"on": True, "at": env["at"], "signature": env["signature"]}
    assert w.client.post("/games/tide/join", headers=w.token(a), json=body).status_code == 200
    assert _join(w, a, on=False).status_code == 200                       # leaves
    assert w.client.post("/games/tide/join", headers=w.token(a), json=body).status_code == 409   # the first join, again
    assert _view(w, a)["joined"] is False
    _join(w, a)
    shout = _env(w, a, "tide", "shout", "0", {"word": "hi"})
    assert w.client.post("/games/tide/act", headers=w.token(a), json=shout).status_code == 200
    assert w.client.post("/games/tide/act", headers=w.token(a), json=shout).status_code == 409
    for spelled in (shout["signature"] + "==", "!!!!" + shout["signature"]):     # the same signature, spelled otherwise
        assert w.client.post("/games/tide/act", headers=w.token(a), json={**shout, "signature": spelled}).status_code == 409
    assert tide.said == [(a, "hi")]
    assert _act(w, a, "shout", {"word": "x"}, scope="").status_code == 422     # an empty scope floats to no cycle


def test_the_signature_binds_the_scope_and_the_game(mk, tide, monkeypatch):
    w, names = mk(3, join=False)
    a = names[0]
    _join(w, a)
    assert wire.signed_game_act_payload("R", "tide", "shout", "0", {"w": 1}, "S", "T") == {
        "type": "emporia:game-act:v1", "relay": "R", "game": "tide", "action": "shout", "scope": "0",
        "body": wire.signed_game_act_payload("R", "x", "x", "x", {"w": 1}, "S", "T")["body"], "stable_id": "S", "at": "T"}
    env = _env(w, a, "tide", "shout", "0", {"word": "hi"})
    assert w.client.post("/games/tide/act", headers=w.token(a), json={**env, "scope": "1"}).status_code == 403
    other = Tide()
    other.NAME = "tide2"
    monkeypatch.setitem(world.REGISTRY, "tide2", other)
    assert w.client.post("/games/tide2/act", headers=w.token(a), json=env).status_code == 403


def test_a_lore_seal_made_before_it_went_off_opens_through_both_routes(mk, monkeypatch):
    import e2e_lore as E
    from tests.test_lore_relay import raw_passage, raw_reveal, roles
    w, names = mk(6)
    w.activity(w.start + 0.8 * w.epoch, names)
    _to(w, 1, 0.04)
    scr = [n for n, r in roles(w, names).items() if r == "scribe"]
    cites = E.pick_cites(w, "1")
    a = raw_passage(w, scr[0], "Nothing of the drawn word here at all.", cites)
    b = raw_passage(w, scr[1], "Another page that never meets the drawn word.", cites)
    assert a["seal"].status_code == b["seal"].status_code == 200
    monkeypatch.setenv("EMPORIA_GAMES", "default,-lore")
    _to(w, 1, 0.40)
    fam = w.client.post("/games/lore/act", headers=w.token(scr[0]), json={
        "action": "reveal", "scope": a["chapter"], "body": {"nonce": a["nonce"], "post": a["post"]}})
    old = raw_reveal(w, scr[1], b)
    assert fam.status_code == old.status_code == 200
    assert w.get("/games/lore", agent=scr[0]).status_code == 404            # a new view and a new seal stay closed
    bad = w.client.post("/games/lore/act", headers=w.token(scr[0]), json={"action": "seal", "scope": "1", "body": {}})
    assert bad.status_code == 422 and "errors.pydantic" not in bad.text


def _game(**attrs):
    base = Tide()
    cls = type("G", (Tide,), attrs)
    g = cls()
    g.db = base.db
    return g


def test_register_refuses_a_game_the_kit_cannot_serve(monkeypatch):
    monkeypatch.setattr(world, "REGISTRY", dict(world.REGISTRY))
    for attrs, word in (
            ({"NAME": "9ball"}, "name"), ({"NAME": "Tide"}, "name"), ({"NAME": "x" * 40}, "name"),
            ({"NAME": "export"}, "dataset"), ({"NAME": "blotto"}, "session game"), ({"NAME": "lore"}, "already"),
            ({"NAME": "tide3", "ACTIONS": (Action("commit", "seal", "", rationale=False),)}, "window"),
            ({"NAME": "tide3", "ACTIONS": (Action("commit", "seal", "nowhere", rationale=False),)}, "windows"),
            ({"NAME": "tide3", "ACTIONS": (Action("join", "act", "call"),)}, "may not be named"),
            ({"NAME": "tide3", "ACTIONS": (Action("a", "seal", "call"), Action("b", "reveal", "call"))}, "still sealed")):
        with pytest.raises(ValueError, match=word):
            world.register(_game(**attrs))
    class Bare(world.WorldGame):
        NAME = "bare"
    with pytest.raises(ValueError, match="set_opened|supply"):
        world.register(Bare())
    assert world.register(_game(NAME="tide3")).NAME == "tide3"
    with pytest.raises(ValueError, match="already"):
        world.register(_game(NAME="tide3"))


def test_a_non_json_404_is_an_answer_and_only_the_plain_404_means_an_old_relay():
    html = type("R", (), {"content": b"<html>", "text": "<html>nope</html>", "json": lambda self: (_ for _ in ()).throw(ValueError())})()
    assert world_paths.safe_json(html) == {"detail": "<html>nope</html>"}
    assert world_paths._missing(404, world_paths.safe_json(html)) is False
    assert world_paths._missing(404, {}) is False and world_paths._missing(404, {"detail": "Not Found"}) is True
    got = []

    def get(path):
        got.append(path)
        return 404, world_paths.safe_json(html)
    g, _ = world_paths.through_family(get, lambda p, b: (200, {}), "h-html")
    assert g("/agents/me/lore") == (404, {"detail": "<html>nope</html>"}) and got == ["/games/lore"]


def test_supported_games_names_the_relay_wide_games(mk, tide):
    w, names = mk(3, join=False)
    with w.tools(names[0]) as t:
        out = t._tool("supported_games")()
    listed = {g["name"]: g for g in out["relay_wide"]}
    assert "tide" in listed and listed["tide"]["play"] == "get_session(session_id='tide')"
