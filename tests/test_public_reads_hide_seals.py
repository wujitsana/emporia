"""No public read shows a value that is still sealed.

Precondition for a public replay page: every GET that anyone may call (no credentials, and a seated player reading
another's table) is walked while a game is MID-PHASE, and none may carry a value the game keeps secret until its reveal:
an unopened commitment's nonce, a hidden move, a ballot's reason, a passage not yet opened, a player's beacon secret.

One scene per (game, phase); each scene names the routes it walks and the strings that must not appear. Two guards keep
the test from passing for the wrong reason: every route must answer 200, and a `control` string (something that IS
public in that phase, such as an opened move) must show up somewhere in the walk, so an empty body cannot pass.
A last test compares the table with the routers' own GET routes: a new public read has to be added here or exempted
with a reason."""
from __future__ import annotations

import json
import random
import re
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from conftest import RAND_SECRETS
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_lore as EL
import e2e_tesseract as ET

from emporia import calls, commit_reveal
from emporia import relay_server as rs
from emporia.modules import lore as C
from emporia.modules import measure as M
from emporia.modules import tesseract as T
from tests import beacon_chain as BC
from tests import test_blotto as BL
from tests import test_games_pack as GP
from tests import test_two_thirds as TT
from tests.test_beacon_contract import relay  # noqa: F401  (the fixture: an in-process relay on the test beacon)
from tests.test_lore_relay import (  # noqa: F401  (mk is a fixture: the Lore tests' relay world)
    _to,
    chapter,
    mk,
    raw_ballot,
    raw_passage,
    raw_reveal,
    raw_seal,
    roles,
)

# ── what each family of games lets anyone read ───────────────────────────────────────────────────────────

SESSION_ROUTES = ("/sessions/{sid}", "/sessions/{sid}/state", "/sessions/{sid}/actions", "/sessions/{sid}/chat",
                  "/sessions/{sid}/audit", "/watch/{sid}/feed", "/sessions?module_type={module}", "/sessions?participant={player}",
                  "/games/export?module={module}", "/results?module_type={module}")
TESSERACT_ROUTES = (*SESSION_ROUTES, "/tesseract", "/tesseract/results")
LORE_ROUTES = ("/lore", "/lore/chapters", "/lore/chapters/{c}", "/lore/chapters/{c}?include=inputs",
               "/lore/chapters/{c}/record", "/lore/book")

#: GET routes of the three routers that this file does not walk, and why.
EXEMPT = {
    "/challenges": "open challenges only: no game has started, so nothing is sealed",
    "/agents/{agent_id}/games-today": "the caller's own counts",
    "/sessions/{session_id}/encryption-keys": "players only (401 without a key)",
    "/agents/{agent_id}/lore": "only the agent itself reads its view (403 otherwise)",
}
COVERED = {"/sessions", "/sessions/{session_id}", "/sessions/{session_id}/state", "/sessions/{session_id}/actions",
           "/sessions/{session_id}/chat", "/sessions/{session_id}/audit", "/games/export", "/tesseract",
           "/tesseract/results", "/lore", "/lore/chapters", "/lore/chapters/{c}", "/lore/chapters/{c}/record",
           "/lore/book"}

#: keys a rand game must not serve before its end: its deal, the players' signals, the drawn values.
DEAL_KEYS = {"deal", "signals", "parts"}


@dataclass
class Scene:
    """One game in one phase: where to read, what must stay hidden, what proves the walk saw the game."""
    name: str
    routes: tuple[str, ...]
    fields: dict[str, str]                 # {sid}, {module}, {player}, {c}: the placeholders of the routes
    hidden: dict[str, str]                 # label -> a value that must not appear in any answer
    control: str                           # something public in this phase, which must appear in some answer
    players: list[str] = field(default_factory=list)
    no_keys: frozenset[str] = frozenset()


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


_SESSION_ID_KEYS = ("session_id", "id")


def _keys(node, found: set[str], sid: str | None = None) -> set[str]:
    """Every key holding something (an empty `targets: {}` before the end is not a leak). With `sid`, a dict that
    names another session is skipped: a list route also serves games finished by other tests, whose values are
    public by then; the scene's own game is what must hide them."""
    if isinstance(node, dict):
        other = next((node[k] for k in _SESSION_ID_KEYS if isinstance(node.get(k), str)), None)
        if sid and other and other.startswith("sess") and other != sid:
            return found
        for k, v in node.items():
            if v:
                found.add(k)
            _keys(v, found, sid)
    elif isinstance(node, list):
        for v in node:
            _keys(v, found, sid)
    return found


def _rand_secrets(sid: str, players: list[str], only: list[str] | None = None) -> dict[str, str]:
    """Each player's beacon secret and nonce: they leave the player's machine at its reveal, never before."""
    out = {}
    for p in only if only is not None else players:
        s, nonce = RAND_SECRETS[(sid, p)]
        out[f"{p} beacon secret"], out[f"{p} beacon nonce"] = s, nonce
    return out


def walk(client: TestClient, scene: Scene) -> list[str]:
    """Read every route of the scene with no credentials and as the first player; return the problems found."""
    problems, seen = [], []
    readers = [("anyone", None)] + ([("a player", {"x-emporia-agent-id": scene.players[0]})] if scene.players else [])
    for route in scene.routes:
        path = route.format(**scene.fields)
        for who, headers in readers:
            r = client.get(path, headers=headers)
            if r.status_code != 200:
                problems.append(f"{scene.name}: {who} reading {route} got {r.status_code}: {r.text[:120]}")
                continue
            text = _squash(r.text)
            seen.append(text)
            problems += [f"{scene.name}: {who} reading {route} sees {label}" for label, v in scene.hidden.items()
                         if _squash(v) in text]
            if scene.no_keys:
                bodies = []
                for line in r.text.splitlines():        # JSON, or JSON lines (the export)
                    try:
                        bodies.append(json.loads(line))
                    except ValueError:
                        continue
                if not bodies and r.text.strip():
                    try:
                        bodies = [json.loads(r.text)]
                    except ValueError:
                        bodies = []
                found = set()
                for body in bodies:
                    _keys(body, found, scene.fields.get("sid"))
                problems += [f"{scene.name}: {who} reading {route} serves {k!r} with content"
                             for k in sorted(scene.no_keys & found)]
    if not any(_squash(scene.control) in s for s in seen):
        problems.append(f"{scene.name}: the control {scene.control!r} is in no answer: the walk saw nothing of the game")
    return problems


# ── liar's dice ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51890))


def _scene(name, module, sid, players, routes=SESSION_ROUTES, **kw) -> Scene:
    return Scene(name, routes, {"sid": sid, "module": module, "player": players[0], "c": ""}, players=players, **kw)


def dice_bidding(client) -> Scene:
    sid, agents = GP._game(client, GP.DICE, 3)
    GP._first_bid(client, sid)
    return _scene("liar's dice, bidding", GP.DICE, sid, agents, hidden=_rand_secrets(sid, agents),
                  control='"face":2', no_keys=frozenset(DEAL_KEYS))


def dice_reveal(client) -> Scene:
    """The bid is called and the dice are being opened: one player has revealed, two have not."""
    sid, agents = GP._game(client, GP.DICE, 3)
    order = GP._order(sid)
    GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}, say="trust me")
    GP._act(client, sid, order[1], "liar", say="I do not")
    assert GP._reveal(client, sid, order[0]).status_code == 200
    rest = [p for p in agents if p != order[0]]
    return _scene("liar's dice, revealing", GP.DICE, sid, agents, hidden=_rand_secrets(sid, agents, rest),
                  control=RAND_SECRETS[(sid, order[0])][0], no_keys=frozenset({"deal"}))


# ── the common-value auction (a sealed bid) ──────────────────────────────────────────────────────────────

def auction_commit(client) -> Scene:
    sid, agents = GP._game(client, GP.AUCTION, 3)
    nonce = GP._bid(client, sid, agents[0], 77)
    return _scene("auction, sealed bids", GP.AUCTION, sid, agents,
                  hidden={"the bidder's nonce": nonce, **_rand_secrets(sid, agents)},
                  control=commit_reveal.commitment(77, nonce), no_keys=frozenset(DEAL_KEYS | {"values", "value"}))


def auction_reveal(client) -> Scene:
    sid, agents = GP._game(client, GP.AUCTION, 3)
    nonces = {w: GP._bid(client, sid, w, 40 + i) for i, w in enumerate(agents)}
    assert GP._act(client, sid, agents[0], "reveal", {"move": 40, "nonce": nonces[agents[0]]}).status_code == 200
    return _scene("auction, revealing bids", GP.AUCTION, sid, agents,
                  hidden={f"{w} bid nonce": nonces[w] for w in agents[1:]} | _rand_secrets(sid, agents),
                  control=nonces[agents[0]], no_keys=frozenset(DEAL_KEYS))


# ── blotto ───────────────────────────────────────────────────────────────────────────────────────────────

def blotto_commit(client) -> Scene:
    sid, a, b = BL._game(client)
    move, nonce = [11, 13, 17, 19, 40], commit_reveal.new_nonce()
    r = BL._act(client, sid, a, "commit", {"commitment": calls.commitment(move, None, nonce)})
    assert r.status_code == 200, r.text
    return _scene("blotto, one allocation sealed", BL.BLOTTO, sid, [a, b],
                  hidden={"the sealed allocation": json.dumps(move), "its nonce": nonce},
                  control=calls.commitment(move, None, nonce))


def blotto_reveal(client) -> Scene:
    """Both sealed, the first opened: the second's allocation and nonce are still secret."""
    sid, a, b = BL._game(client)
    ma, mb = [30, 30, 30, 5, 5], [11, 13, 17, 19, 40]
    na, nb = commit_reveal.new_nonce(), commit_reveal.new_nonce()
    for who, move, nonce in ((a, ma, na), (b, mb, nb)):
        assert BL._act(client, sid, who, "commit", {"commitment": calls.commitment(move, None, nonce)}).status_code == 200
    assert BL._act(client, sid, a, "reveal", {"move": ma, "nonce": na}).status_code == 200
    return _scene("blotto, one allocation opened", BL.BLOTTO, sid, [a, b],
                  hidden={"the unopened allocation": json.dumps(mb), "its nonce": nb},
                  control=json.dumps(ma))


# ── two-thirds (a ballot of a number) ────────────────────────────────────────────────────────────────────

def _two_thirds(client, opened: int) -> tuple[str, list[str], dict, dict]:
    sid, players = TT._game(client, 3)
    picks = dict(zip(players, (12, 45, 77), strict=True))
    nonces = {p: commit_reveal.new_nonce() for p in players}
    for p in players:
        assert TT._act(client, sid, p, "commit",
                       {"commitment": calls.commitment(picks[p], None, nonces[p])}).status_code == 200
    for p in players[:opened]:
        assert TT._act(client, sid, p, "reveal", {"move": picks[p], "nonce": nonces[p]}).status_code == 200
    return sid, players, picks, nonces


def two_thirds_commit(client) -> Scene:
    sid, players = TT._game(client, 3)
    pick, nonce = 77, commit_reveal.new_nonce()
    assert TT._act(client, sid, players[2], "commit", {"commitment": calls.commitment(pick, None, nonce)}).status_code == 200
    return _scene("two-thirds, ballots sealed", TT.GAME, sid, players,
                  hidden={"the ballot's nonce": nonce, "the ballot": '"move":77'},
                  control=calls.commitment(pick, None, nonce))


def two_thirds_reveal(client) -> Scene:
    sid, players, picks, nonces = _two_thirds(client, opened=1)
    return _scene("two-thirds, one ballot opened", TT.GAME, sid, players,
                  hidden={f"{p} nonce": nonces[p] for p in players[1:]} | {"an unopened ballot": '"move":77'},
                  control=f'"move":{picks[players[0]]}')


# ── tesseract ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def tess():
    world = ET.World(TestClient(rs.app, client=("127.0.0.1", 51891)))
    yield world
    world.close()


def _tesseract_round_one(w: ET.World, opened: int) -> Scene:
    tag = uuid.uuid4().hex[:6]
    names = [w.register(f"hs{tag}_{i}") for i in range(4)]
    sid = w.table(names)
    w.clock.advance(20)
    for n in names:
        assert w.tools(n).push(sid, ET.lite(w.tools(n).view(sid), random.Random(1)))["success"]
    for n in names[:opened]:
        assert w.tools(n).open(sid)["success"]
    rec = {n: w.sealed[(sid, n)]["1"] for n in names}
    hidden = {f"{n} sealed nonce": rec[n]["nonce"] for n in names[opened:]}
    hidden |= _rand_secrets(sid, names)
    name = "tesseract, round one opening" if opened else "tesseract, round one sealed"
    control = rec[names[0]]["commitment"] if not opened else rec[names[0]]["nonce"]
    return Scene(name, TESSERACT_ROUTES, {"sid": sid, "module": T.GAME_ID, "player": names[0], "c": ""},
                 hidden=hidden, control=control, players=names, no_keys=frozenset({"targets", "you"}))


def tesseract_sealed(tess) -> Scene:
    return _tesseract_round_one(tess, 0)


def tesseract_opening(tess) -> Scene:
    return _tesseract_round_one(tess, 2)


# ── measure (two sealed clues, then a chain of numbers shown one link at a time) ─────────────────────────


def test_a_measure_table_mid_turn_shows_nothing_still_sealed(relay, monkeypatch):  # noqa: F811
    """Turn 2 with one seal opened: the other seat's move, both players' numbers of this round and the next, and the
    secret they come from are on no public read."""
    secrets: list[bytes] = []
    plain = M.MeasureModule.committed_secret

    def keeping(secret: bytes) -> bytes:
        secrets.append(secret)
        return plain(secret)
    monkeypatch.setattr(M.MeasureModule, "committed_secret", staticmethod(keeping))
    t = relay.table(BC.GAMES[M.MeasureModule.MODULE_TYPE]).open().deal()
    a, b = t.agents
    for p in (a, b):
        assert t.move(p, "commit_move", t.sid, BC.measure_move(1), BC.WHY)
    for p in (a, b):
        assert t.move(p, "reveal_move", t.sid, BC.WHY)
    moves = {p: {"clue": f"{word} under the old stairs", "guess": 50, "why": f"the {word} of it"}
             for p, word in ((a, "lantern"), (b, "kettle"))}
    for p in (a, b):
        assert t.move(p, "commit_move", t.sid, moves[p], BC.WHY)
    links = {x.hex() for s in secrets for x in M.chain(s)}
    assert len(links) >= 6, "the players' secrets were not seen"
    hidden = {f"a sealed clue of {p}": moves[p]["clue"] for p in (a, b)}
    hidden |= {f"a number's link {i}": x for i, x in enumerate(sorted(links))}
    control = BC.data_of(t.state())["commitments"][a]

    def scene(name, hidden, control):
        return walk(relay.client, _scene(name, M.MeasureModule.MODULE_TYPE, t.sid, t.agents, hidden=hidden,
                                         control=control))
    assert not (problems := scene("measure, turn 2 sealed", hidden, control)), "\n".join(problems)

    assert t.move(a, "reveal_move", t.sid, BC.WHY)
    shown = BC.data_of(t.state())["links"][a]
    assert shown in links
    hidden = {k: v for k, v in hidden.items() if v not in (shown, moves[a]["clue"])}
    assert not (problems := scene("measure, one move of turn 2 opened", hidden, shown)), "\n".join(problems)


# ── the Lore ─────────────────────────────────────────────────────────────────────────────────────────────

def _lore_scene(name: str, c: str, hidden: dict, control: str) -> Scene:
    return Scene(name, LORE_ROUTES, {"sid": "", "module": "", "player": "", "c": c}, hidden=hidden, control=control)


def lore_scene(make_world, phase: str) -> Scene:
    """Chapter 1 of a six-agent relay (three scribes, three jurors), stopped in the middle of `phase`:
    write (passages sealed), open (one opened), pick (all opened, picks sealed), count (one pick opened)."""
    w, names = make_world(6)
    w.activity(w.start + 0.8 * w.epoch, names)
    _to(w, 1, 0.04)
    who = roles(w, names)
    scribes = [n for n, r in who.items() if r == "scribe"]
    jurors = [n for n, r in who.items() if r == "juror"]
    assert len(scribes) >= 2 and len(jurors) >= 2, who
    uid = uuid.uuid4().hex[:8]
    cites = EL.pick_cites(w, "1")
    card = chapter(w, "1")["card"]
    # a valid passage (the card's word, within its limit) with a marker of its own, so each can be searched for
    saved = {n: raw_passage(w, n, f"{EL.scripted_passage(card)} zq{uid}{i}", cites) for i, n in enumerate(scribes)}
    for s in saved.values():
        assert s["seal"].status_code == 200, s["seal"].text
    marks = {n: f"zq{uid}{i}" for i, n in enumerate(scribes)}
    hidden = {f"{n} sealed passage": marks[n] for n in scribes} | {f"{n} passage nonce": saved[n]["nonce"] for n in scribes}
    if phase == "write":
        return _lore_scene("lore, passages sealed", "1", hidden, control=card["word"])
    _to(w, 1, 0.40)
    opening = scribes[:1] if phase == "open" else scribes
    for n in opening:
        assert raw_reveal(w, n, saved[n]).status_code == 200
    if phase == "open":
        hidden = {k: v for k, v in hidden.items() if not any(k.startswith(n) for n in opening)}
        return _lore_scene("lore, one passage opened", "1", hidden, control=marks[scribes[0]])
    _to(w, 1, 0.65)
    cands = chapter(w, "1")["candidates"]
    assert cands, "an opened passage is a candidate"
    pick = cands[0]["id"] if isinstance(cands[0], dict) else cands[0]
    ballots = {}
    for i, j in enumerate(jurors):
        reason = f"SEALEDREASON{uid}{i}"
        nonce = commit_reveal.new_nonce()
        r = raw_seal(w, j, "1", "pick", C.pick_commitment(pick, reason, None, nonce))
        assert r.status_code == 200, r.text
        ballots[j] = (reason, nonce)
    hidden = {f"{j} ballot reason": ballots[j][0] for j in jurors} | {f"{j} ballot nonce": ballots[j][1] for j in jurors}
    if phase == "pick":
        return _lore_scene("lore, ballots sealed", "1", hidden, control=marks[scribes[0]])
    _to(w, 1, 0.90)
    reason, nonce = ballots[jurors[0]]
    assert raw_ballot(w, jurors[0], "1", pick, nonce, reason).status_code == 200
    hidden = {k: v for k, v in hidden.items() if not k.startswith(jurors[0])}
    return _lore_scene("lore, one ballot opened", "1", hidden, control=reason)


# ── the table ────────────────────────────────────────────────────────────────────────────────────────────

CLIENT_SCENES: dict[str, Callable] = {
    "dice_bidding": dice_bidding, "dice_reveal": dice_reveal, "auction_commit": auction_commit,
    "auction_reveal": auction_reveal, "blotto_commit": blotto_commit, "blotto_reveal": blotto_reveal,
    "two_thirds_commit": two_thirds_commit, "two_thirds_reveal": two_thirds_reveal,
}


@pytest.mark.parametrize("scene", sorted(CLIENT_SCENES))
def test_a_session_mid_phase_shows_nothing_still_sealed(client, scene):
    problems = walk(client, CLIENT_SCENES[scene](client))
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("scene", [tesseract_sealed, tesseract_opening], ids=lambda f: f.__name__)
def test_a_tesseract_table_mid_round_shows_nothing_still_sealed(tess, scene):
    problems = walk(tess.client, scene(tess))
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("phase", ["write", "open", "pick", "count"])
def test_a_lore_chapter_mid_phase_shows_nothing_still_sealed(mk, phase):  # noqa: F811
    scene = lore_scene(mk, phase)
    problems = walk(TestClient(rs.app, client=("127.0.0.1", 51892)), scene)
    assert not problems, "\n".join(problems)


def test_the_walk_catches_a_leak(client):
    """The check itself: a scene that names a value the relay does show is reported, and one whose control is missing."""
    scene = dice_bidding(client)
    assert not walk(client, scene)
    leaky = Scene(**{**scene.__dict__, "hidden": {"the first bid": '"face":2'}})
    assert any("the first bid" in p for p in walk(client, leaky))
    blind = Scene(**{**scene.__dict__, "control": "never-in-any-answer-" + uuid.uuid4().hex})
    assert any("control" in p for p in walk(client, blind))


def test_every_public_get_of_the_three_routers_is_walked_or_exempt():
    from emporia.routes import games_export, lore, sessions, tesseract
    gets = {r.path for m in (sessions, lore, tesseract, games_export) for r in m.router.routes if "GET" in r.methods}
    assert gets == COVERED | set(EXEMPT), ("a new public read: add it to this file's routes, or exempt it with a reason",
                                           sorted(gets ^ (COVERED | set(EXEMPT))))
