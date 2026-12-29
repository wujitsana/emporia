"""One beacon client path: the agent's tools and the SDK send the same thing.

Both go through `emporia.rand_moves` (`tests/test_rand_moves.py` is its table of decisions). Here the two clients
are driven over the same relay answers, with the same secret, the same clock and the same served session, and the
beacon part of each request must be equal byte for byte, signatures included: what a create carries (the creation
round a dealt game names, the creator's commitment and signed set), what a join carries, and the first move (the
round a drawn move names, the kept secret a reveal carries, a move that is not sent). The relay is stood in for
by its answers; nothing here touches the network.

The source tests at the end keep a second path from growing back: the commitment steps of `rand_client` are
reached only through the core, and every client asks the core for its plan.
"""
from __future__ import annotations

import ast
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx
import pytest

import emporia
from emporia import beacon_clock, identity, rand, rand_client, round_gate, wire
from emporia.agent_sdk import EmporiaAgent
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules

RELAY = "http://testserver"
SID = "sess_one_path"
BLOTTO, SPILLWAY, BARGAIN, DICE, AUCTION = ("emporia:blotto:v2", "emporia:spillway:v1", "emporia:bargain:v2",
                                            "emporia:liars-dice:v1", "emporia:cv-auction:v1")
WHY = "a move made to compare what the two client paths send to the relay"
CLEAN = {"round": 9, "note": "a private view with nothing against the move"}
STOP = rand_client.stop_message("a commitment was changed")
#: a secret and a nonce both paths commit to (built from parts: nothing here is a real key)
SECRET, NONCE = "5a" * 32, "c3" * 32
MESSAGE_NONCE = "one-path-" + "7" * 16
SRC = Path(emporia.__file__).parent


def commit_games() -> list[str]:
    load_bundled_modules()
    return sorted(t for t, c in MODULE_REGISTRY.items() if getattr(c, "USES_RAND", False))


def canon(part) -> bytes:
    return json.dumps(part, sort_keys=True, separators=(",", ":")).encode()


class _Answer:
    """A relay answer as the tools' `_bearer_request` returns one."""
    headers: dict = {}

    def __init__(self, code: int, body):
        self.status_code, self._body = code, body
        self.text = json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


class Relay:
    """A relay stood in for by its answers: every read gets `served`, every write is kept in `posted` and taken."""

    def __init__(self):
        self.served: dict = {}
        self.posted: list[tuple[str, dict]] = []

    def answer(self, method: str, url: str, body) -> tuple[int, dict]:
        if method == "post":
            self.posted.append((url, body))
            if url.endswith("/sessions"):
                return 200, {"session_id": wire.session_id_for(body["nonce"])}
            return 200, dict(self.served)
        if url.endswith("/games"):
            return 200, {"games": []}
        if "/modules" in url:
            return 200, {"modules": []}
        return 200, self.served

    def last(self, suffix: str) -> dict:
        sent = [body for url, body in self.posted if url.endswith(suffix)]
        assert sent, f"nothing was sent to {suffix}: {[url for url, _ in self.posted]}"
        return sent[-1]


class Paths:
    """One agent with both clients over one relay: the MCP tools (`m`) and the SDK (`agent`)."""

    def __init__(self, me: str, m, agent: EmporiaAgent, relay: Relay, now: float):
        self.me, self.m, self.agent, self.relay, self.now = me, m, agent, relay, now

    def record(self, session_id: str) -> Path:
        return self.m._rand_file(self.me, session_id)

    def kept(self, session_id: str) -> dict:
        path = self.record(session_id)
        return json.loads(path.read_text()) if path.exists() else {}

    def forget(self, session_id: str) -> None:
        self.record(session_id).unlink(missing_ok=True)

    def keep(self, session_id: str, rec: dict) -> None:
        with self.m._commitments(self.record(session_id)) as saved:
            saved.clear()
            saved.update(rec)


@pytest.fixture
def paths(monkeypatch):
    from emporia import mcp_server as m
    me = f"op_{uuid.uuid4().hex[:6]}"
    relay, now = Relay(), float(int(time.time()))
    # the same secret, the same game id and the same clock on both paths
    monkeypatch.setattr(rand, "new_secret", lambda: (SECRET, NONCE))
    monkeypatch.setattr(wire, "new_message_nonce", lambda: MESSAGE_NONCE)
    monkeypatch.setattr(beacon_clock, "_local", lambda: now)
    monkeypatch.setattr(EmporiaAgent, "_clock", staticmethod(lambda: now))
    # the tools, with the relay's answers and none of the guards that are not the beacon's
    monkeypatch.setattr(m, "RELAY_URL", RELAY)
    monkeypatch.setattr(m, "AGENT_ID", me)
    monkeypatch.setattr(m, "_bearer_request",
                        lambda method, url, **kw: _Answer(*relay.answer(method, url, kw.get("json"))))
    for guard in ("_playbook_refusal", "_playbook_refusal_runner", "_playbook_session_refusal",
                  "_open_games_refusal", "_operator_cap_refusal"):
        monkeypatch.setattr(m, guard, lambda *a, **k: None)
    monkeypatch.setattr(m, "_offer_session", lambda *a, **k: False)
    monkeypatch.setattr(m, "_counterparties", lambda *a, **k: {})
    # the SDK, over the same answers
    agent = EmporiaAgent(relay_url=RELAY, agent_id=me, public_key_hex=identity.get_public_key_hex(me),
                         client_name="sdk", model="none")

    async def request(method: str, url: str, **kw):
        code, body = relay.answer(method, url, kw.get("json"))
        return httpx.Response(code, json=body, request=httpx.Request(method.upper(), url))

    async def not_offered(session_id: str) -> bool:
        return False
    agent._bearer_request = request
    agent._offer_session = not_offered
    both = Paths(me, m, agent, relay, now)
    assert agent._rand_path(SID) == both.record(SID), "both clients keep the secret of a game in one file"
    return both


def waiting_table(game: str) -> dict:
    """A table with one seat taken, as a join reads it: the creator's commitment is listed."""
    commits = {"x": {"seat": 0, "stable_id": "st-x", "hash": "ab" * 32, "beacon_round": 1000, "at": "t",
                     "signature": "sig"}}
    return {"session_id": SID, "module_type": game, "status": "waiting", "participants": ["x"], "step_number": 0,
            "payment_rules": {}, "config": {"players": 2, "rand": {"scope": SID, "commits": commits}},
            "state": {"data": {"rand": {"scope": SID, "commits": commits}}}}


def running_table(game: str, me: str, data: dict | None = None) -> dict:
    return {"session_id": SID, "module_type": game, "status": "active", "participants": ["x", me], "step_number": 4,
            "payment_rules": {}, "config": {}, "state": {"data": data or {}}}


# ── a create ─────────────────────────────────────────────────────────────────────────────────────────────────

def _create_part(body: dict) -> dict:
    return {k: body[k] for k in ("module_type", "config", "rand_commit", "rand_seen") if k in body}


@pytest.mark.parametrize("game, config", [*[(g, {}) for g in commit_games()], (BLOTTO, {"dealt": True}), (BLOTTO, {})])
def test_a_create_carries_the_same_beacon_fields_on_both_paths(paths, game, config):
    made_id = wire.session_id_for(MESSAGE_NONCE)
    out = paths.m._create_session(game, agent_id=paths.me, config=dict(config))
    assert out.get("success") is True, out
    by_tool, kept_by_tool = paths.relay.last("/sessions"), paths.kept(made_id)
    paths.forget(made_id)
    made = asyncio.run(paths.agent.create_session(game, config=dict(config)))
    assert made["session_id"] == made_id
    by_sdk, kept_by_sdk = paths.relay.last("/sessions"), paths.kept(made_id)
    assert by_tool is not by_sdk and canon(_create_part(by_tool)) == canon(_create_part(by_sdk))
    assert kept_by_tool == kept_by_sdk, "and both keep the same secret record"
    if game in commit_games():
        commit = by_tool["rand_commit"]
        cls, secret = MODULE_REGISTRY[game], bytes.fromhex(SECRET)
        first = cls.committed_secret(cls, secret) if cls.COMMIT_CHAIN else secret      # Measure: the chain's first link
        assert commit["hash"] == rand.commit_hash(first, bytes.fromhex(NONCE)) == kept_by_tool["hash"]
        assert commit["beacon_round"] == round_gate.name("commit", paths.now)
        assert by_tool["rand_seen"]["seen"] == rand.seen_hash([], 0) and "weights_round" not in by_tool["config"]
    else:
        assert "rand_commit" not in by_tool and "rand_seen" not in by_tool and kept_by_tool == {}


def test_the_sdks_dealt_blotto_create_carries_weights_round(paths):
    """The SDK named the round only for a game with commitments, and Blotto keeps none: its dealt game went out
    with no `weights_round` and the relay refused it. The tools named it from the beacon clock. One place now."""
    load_bundled_modules()
    assert not getattr(MODULE_REGISTRY[BLOTTO], "USES_RAND", False), "the case: a creation draw without commitments"
    asyncio.run(paths.agent.create_session(BLOTTO, config={"dealt": True, "rounds": 1}))
    sent = paths.relay.last("/sessions")
    assert sent["config"] == {"dealt": True, "rounds": 1, "weights_round": round_gate.name("weights", paths.now)}
    assert not rand.commit_round_problem(sent["at"], sent["config"]["weights_round"]), "a round the relay takes"
    assert "rand_commit" not in sent, "a public draw: no commitment goes with it"
    # a round the caller named is the caller's
    asyncio.run(paths.agent.create_session(BLOTTO, config={"dealt": True, "weights_round": 77}))
    assert paths.relay.last("/sessions")["config"] == {"dealt": True, "weights_round": 77}


# ── a join ───────────────────────────────────────────────────────────────────────────────────────────────────

def _join_part(body: dict) -> dict:
    return {k: body[k] for k in ("agent_id", "rand_commit", "rand_seen") if k in body}


@pytest.mark.parametrize("game", commit_games())
def test_a_join_carries_the_same_commitment_and_signed_set_on_both_paths(paths, game):
    paths.relay.served = table = waiting_table(game)
    out = paths.m.join_session(SID, agent_id=paths.me)
    assert out.get("success") is True, out
    by_tool, kept_by_tool = paths.relay.last("/join"), paths.kept(SID)
    paths.forget(SID)
    asyncio.run(paths.agent.join_session(SID))
    by_sdk, kept_by_sdk = paths.relay.last("/join"), paths.kept(SID)
    assert by_tool is not by_sdk and canon(_join_part(by_tool)) == canon(_join_part(by_sdk))
    seen = rand.seen_hash(table["config"]["rand"]["commits"].values(), 1)
    assert by_tool["rand_seen"]["seen"] == seen and by_tool["rand_commit"]["hash"] == kept_by_tool["hash"]
    assert kept_by_tool == kept_by_sdk
    assert kept_by_tool["seat"] == 1 and kept_by_tool["seen"] == seen and kept_by_tool["bound"] == {"x": ["ab" * 32, 1000]}
    assert kept_by_tool["seen_all_at"] == paths.now, "the last to join has seen every commitment"


def test_neither_path_joins_a_table_whose_listed_set_is_not_its_own(paths):
    table = waiting_table(DICE)
    table["config"]["rand"]["commits"]["x"]["seen"] = "5a" * 32          # x signed a set that is not this table's
    paths.relay.served = table
    out = paths.m.join_session(SID, agent_id=paths.me)
    with pytest.raises(ValueError) as refused:
        asyncio.run(paths.agent.join_session(SID))
    assert out["success"] is False and out["error"] == str(refused.value)
    assert out["error"].startswith("not joined: x signed a different set") and out["error"].endswith("Nothing was sent")
    assert not [url for url, _ in paths.relay.posted if url.endswith("/join")] and paths.kept(SID) == {}


# ── the first move ───────────────────────────────────────────────────────────────────────────────────────────

def _move_part(body: dict) -> dict:
    return {k: body[k] for k in ("agent_id", "action_type", "payload")}


def _clean_views(paths, monkeypatch, view=CLEAN) -> None:
    monkeypatch.setattr(paths.m, "_rand_private", lambda aid, sess: view)
    paths.agent._rand_private_sync = lambda sess: view


def test_a_drawn_first_move_names_the_same_round_on_both_paths(paths, monkeypatch):
    """Spillway's drop: the agent types the channel, its client adds the round the next gate is drawn from."""
    last = rand.client_turn_round(time.time()) + 10   # the round the move before named (past the lead): the next is one later
    paths.relay.served = running_table(SPILLWAY, paths.me, {"rand": {"round": 5}, "moves": [
        {"n": 1, "by": "x", "channel": 1, "round": last}]})
    _clean_views(paths, monkeypatch)
    out = paths.m.submit_action(SID, "drop", {"channel": 2}, WHY, agent_id=paths.me)
    assert out.get("success") is True, out
    by_tool = paths.relay.last("/action")
    asyncio.run(paths.agent.submit_action(SID, "drop", {"channel": 2}, WHY))
    by_sdk = paths.relay.last("/action")
    assert by_tool is not by_sdk and canon(_move_part(by_tool)) == canon(_move_part(by_sdk))
    assert by_tool["payload"] == {"channel": 2, "round": last + 1}


# (Measure is not here: its secret is never sent whole, `tests/test_measure.py`)
@pytest.mark.parametrize("game", [g for g in commit_games() if g not in (SPILLWAY, "emporia:measure:v1")])
def test_the_secrets_reveal_carries_the_kept_secret_on_both_paths(paths, monkeypatch, game):
    """Both paths send the same kept secret once the end is signed (`signed_end.end_problem`, the one check both ask:
    its own tests, B-DRAW-6, read real logs; this fake table holds none, so the check answers "ended" here)."""
    from emporia import signed_end
    monkeypatch.setattr(signed_end, "end_problem", lambda *a, **k: "")
    paths.relay.served = running_table(game, paths.me)
    paths.keep(SID, {"s": SECRET, "nonce": NONCE, "seat": 1, "hash": "h"})
    out = paths.m.submit_action(SID, "reveal", {}, WHY, agent_id=paths.me)
    assert out.get("success") is True, out
    by_tool = paths.relay.last("/action")
    asyncio.run(paths.agent.submit_action(SID, "reveal", {}, WHY))
    by_sdk = paths.relay.last("/action")
    assert by_tool is not by_sdk and canon(_move_part(by_tool)) == canon(_move_part(by_sdk))
    assert by_tool["payload"] == {"s": SECRET, "nonce": NONCE}


@pytest.mark.parametrize("game, verb", [(BARGAIN, "accept"), (DICE, "liar"), (AUCTION, "commit"), (SPILLWAY, "drop")])
def test_neither_path_sends_a_move_on_a_draw_it_refused(paths, monkeypatch, game, verb):
    paths.relay.served = running_table(game, paths.me)
    _clean_views(paths, monkeypatch, STOP)
    out = paths.m.submit_action(SID, verb, {}, WHY, agent_id=paths.me)
    with pytest.raises(ValueError) as refused:
        asyncio.run(paths.agent.submit_action(SID, verb, {}, WHY))
    assert out["success"] is False and out["error"] == str(refused.value) == STOP["error"]
    assert paths.relay.posted == [], "nothing was signed or sent"


# ── the source: one path, and nothing beside it ──────────────────────────────────────────────────────────────

#: every client of a game that draws: the tools, the SDK, Tesseract's client
CLIENTS = [*sorted((SRC / "mcp_tools").glob("*.py")), SRC / "agent_sdk.py", SRC / "tesseract_client.py"]
#: the commitment steps of `rand_client` that only the core calls
CORE_ONLY = ("make_commit", "bind_seen", "note_kept")


def _uses(path: Path, names: tuple[str, ...]) -> list[str]:
    """Each use of one of `names` in the code of `path` (an attribute, a bare name or an import), as "name:line"."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Attribute) and node.attr in names:
            found.append(f"{node.attr}:{node.lineno}")
        elif isinstance(node, ast.Name) and node.id in names:
            found.append(f"{node.id}:{node.lineno}")
        elif isinstance(node, ast.ImportFrom):
            found += [f"{a.name}:{node.lineno}" for a in node.names if a.name in names]
    return found


def test_the_tools_and_the_sdk_reach_the_commitment_steps_only_through_the_core():
    assert len(CLIENTS) > 10, "the tool modules were found"
    beside = {str(p.relative_to(SRC)): hits for p in CLIENTS if (hits := _uses(p, CORE_ONLY))}
    assert not beside, f"a commitment step called beside emporia.rand_moves (a second path): {beside}"
    core = {use.split(":")[0] for use in _uses(SRC / "rand_moves.py", CORE_ONLY)}
    assert core == set(CORE_ONLY), "and the core is where they are called"


@pytest.mark.parametrize("name, calls", [
    ("mcp_tools/sessions.py", ("rand_moves.create_extras(", "rand_moves.join_plan(", "rand_moves.join_done(",
                               "rand_moves.join_undone(", "rand_moves.join_refused(", "rand_moves.commits(")),
    ("mcp_tools/moves.py", ("rand_moves.move_plan(",)),
    ("mcp_tools/turns.py", ("rand_moves.gate_step(",)),
    ("agent_sdk.py", ("rand_moves.create_extras(", "rand_moves.join_plan(", "rand_moves.join_done(",
                      "rand_moves.join_undone(", "rand_moves.join_refused(", "rand_moves.commits(",
                      "rand_moves.move_plan(", "rand_moves.gate_step(")),
    ("tesseract_client.py", ("rand_moves.move_plan(", "rand_moves.gate_step(")),
    ("game_kit/actions.py", ("rand_moves.turn_round(",)),
])
def test_every_client_asks_the_core_for_its_plan(name, calls):
    text = (SRC / name).read_text(encoding="utf-8")
    for call in calls:
        assert call in text, f"{name} does not call {call}"


def test_no_client_names_a_round_or_times_a_wait_for_itself():
    """The creation round, the commitment's round and the gate's wait each have one home."""
    for path in CLIENTS:
        text = path.read_text(encoding="utf-8")
        for own in ('name("weights"', "CLIENT_LEAD_ROUNDS", "GATE_WAIT_MAX_S", "GATE_POLL_S", "gate_wait_s("):
            assert own not in text, f"{path.relative_to(SRC)} has its own {own}"
    core = (SRC / "rand_moves.py").read_text(encoding="utf-8")
    assert 'round_gate.name("weights", now)' in core and "rand_game.GATE_WAIT_MAX_S" in core


def test_the_core_does_no_io_and_reads_no_clock():
    """`rand_moves` is plain decisions: the request, the clock, the secret file and the key are its callers'."""
    tree = ast.parse((SRC / "rand_moves.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    allowed = {"__future__.annotations", "logging", "collections.abc.Callable", "contextlib.AbstractContextManager",
               "dataclasses.dataclass", "typing.Any", "emporia.rand_client", "emporia.rand_confirm", "emporia.clock_rounds", "emporia.due_rounds", "emporia.rand_game", "emporia.round_gate", "emporia.turn_witness",
               "emporia.wire.ERR_TABLE_CHANGED", "emporia.wire.ERR_ROUND_NEAR", "emporia.wire.error_code"}
    assert imported <= allowed, f"the core imports something new: {sorted(imported - allowed)}"
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not called & {"time", "now", "sleep", "post", "request", "read_text", "write_text", "open"}, \
        "no clock, no sleep, no request and no file in the core"


def test_a_round_handed_to_the_relay_is_checked_once():
    """`beacon.fetch` gives a signature only after it has checked it against the pinned key (tests/test_rand.py), and
    one check costs a quarter of a second of pure-Python pairing: the hand-over does not check it a second time."""
    import inspect

    from emporia.mcp_tools import sessions
    src = inspect.getsource(sessions._hand_over_round)
    assert "beacon.fetch(" in src and "beacon.verify(" not in src
    from emporia import beacon
    assert "verify(round_no" in inspect.getsource(beacon.fetch)
