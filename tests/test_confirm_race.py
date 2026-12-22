"""B-COMMIT-6: confirmations of the closed table that race, and the tries that follow.

Every owed seat signs its confirmation on the same table-full frame and the relay takes one act of a table at a time, so
of the seats that send at once one is taken and the others are told the log's head moved (409, code `table_changed`).
The client reads the table again and signs over the new head, in the one step both clients make
(`rand_moves.confirm_table`); the bridge makes the step again on its next pass when no try was taken, and after a
(re)connect it looks for a table that filled while its line was down.

Client paths: each relay test runs through the agent's MCP tool (`mcp_tools.sessions._confirm_table`, the step the bridge
and every tool read call) and through the SDK (`EmporiaAgent._confirm_table`, the step `get_session` and the listener
call), against this tree's relay in the test process. The bridge tests drive `autoreveal.AutoReveal` and `bridge.run`.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import json
from typing import Any

import pytest

from emporia import autoreveal as A
from emporia import beacon_clock, rand, rand_confirm, rand_moves, round_gate
from emporia.wire import ERR_TABLE_CHANGED
from tests import beacon_chain as BC
from tests import silent_seat as SS
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.test_rand_confirm import _body, _open, _post, _rule

pytestmark = pytest.mark.real_beacon

TESSERACT = "emporia:tesseract:v2"
MOVED = {"code": ERR_TABLE_CHANGED, "message": "the log moved since you read it"}
#: What the relay says in plain words, with no code, for a confirmation that never passes.
OTHER_SET = "table_changed: that is not the closed set or the round this table holds"
CLOSED = "confirm_closed: the table's round is too near, and this relay takes no confirmation now"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The wait between two tries is the tools' own `time.sleep`: none in a test."""
    monkeypatch.setattr(rand_moves, "CONFIRM_WAIT_S", (0.0, 0.0))


class _Answer:
    """A relay's answer, made up by a test."""

    headers: dict[str, str] = {}

    def __init__(self, status: int, detail: Any) -> None:
        self.status_code, self._body = status, {"detail": detail}
        self.text = json.dumps(self._body)
        self.content = self.text.encode()

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        pass


def _table(relay, monkeypatch, seats: int) -> BC.Table:  # noqa: F811
    """A full Tesseract table of `seats` seats that all declared the confirmation; none has confirmed (no seat has read
    the full table through a client yet)."""
    game = dataclasses.replace(BC.GAMES[TESSERACT], seats=seats, config={"players": seats})
    return _open(relay.table(game), (True,) * seats, monkeypatch)


def _owed(relay, t: BC.Table) -> list[str]:  # noqa: F811
    return list(_rule(relay.raw(t.sid, t.agents[0]))["owed"])


def _confirmed(relay, t: BC.Table) -> list[str]:  # noqa: F811
    return sorted(_rule(relay.raw(t.sid, t.agents[0])).get("confirms") or {})


class Tools:
    """The agent's MCP tool path: `_confirm_table`, as the bridge and every tool read call it."""

    def __init__(self, relay, t: BC.Table, monkeypatch) -> None:  # noqa: F811
        self.relay, self.t, self.patch = relay, t, monkeypatch

    def confirm(self, agent: str, seen: dict[str, Any] | None = None) -> str:
        return self.t.tool(agent, "_confirm_table", agent, self.t.sid, seen or self.relay.raw(self.t.sid, agent))

    def script(self, agent: str, answers: list[_Answer]) -> list[Any]:
        """The first confirmations posted get `answers` in place of the relay's; the list returned counts every post."""
        sent: list[Any] = []
        real = self.relay.wire.post

        def post(url, **kw):
            if str(url).split("?")[0].endswith("/rand_confirm"):
                sent.append(kw.get("json"))
                if answers:
                    return answers.pop(0)
            return real(url, **kw)
        self.patch.setattr(self.relay.wire, "post", post)
        return sent

    def close(self) -> None:
        pass


class Sdk:
    """The SDK path: `EmporiaAgent._confirm_table`, as `get_session` and the listener call it."""

    def __init__(self, relay, t: BC.Table, monkeypatch) -> None:  # noqa: F811
        self.relay, self.t, self.sdk = relay, t, SS.Sdk(t)

    def confirm(self, agent: str, seen: dict[str, Any] | None = None) -> str:
        return self.sdk.loop.run_until_complete(
            self.sdk.agents[agent]._confirm_table(self.t.sid, seen or self.relay.raw(self.t.sid, agent)))

    def script(self, agent: str, answers: list[_Answer]) -> list[Any]:
        sent: list[Any] = []
        one = self.sdk.agents[agent]
        real = one._bearer_request

        async def request(method, url, **kw):
            if method == "post" and str(url).endswith("/rand_confirm"):
                sent.append(kw.get("json"))
                if answers:
                    return answers.pop(0)
            return await real(method, url, **kw)
        one._bearer_request = request
        return sent

    def close(self) -> None:
        self.sdk.close()


CLIENTS = {"mcp": Tools, "sdk": Sdk}


@contextlib.contextmanager
def _client(name: str, relay, t: BC.Table, monkeypatch):  # noqa: F811
    c = CLIENTS[name](relay, t, monkeypatch)
    try:
        yield c
    finally:
        c.close()


# ── which answers pass on another try ─────────────────────────────────────────────────────────────────────────────

def test_a_race_is_told_from_a_refusal_by_the_relays_code_and_never_by_its_words():
    assert rand_moves.passes_later(409, MOVED) is True, "the log's head moved: the relay's own code"
    for words in (OTHER_SET, CLOSED, "you owe no confirmation at this table", "this table states no confirmation rule",
                  "you confirmed this table already, with other words", "the log moved since you read it"):
        assert rand_moves.passes_later(409, words) is False, words
    assert rand_moves.passes_later(409, {"code": "other", "message": "table_changed"}) is False
    assert all(rand_moves.passes_later(code) for code in (401, 408, 425, 429, 500, 502, 503))
    assert not any(rand_moves.passes_later(code, MOVED) for code in (400, 403, 404, 422))

    @contextlib.contextmanager
    def store():
        yield {}
    assert rand_moves.confirmation_answer(store, 409, MOVED) == "again"
    assert rand_moves.confirmation_answer(store, 409, OTHER_SET) == "refused"
    assert rand_moves.confirmation_answer(store, 403, "the signature does not verify") == "refused"
    assert rand_moves.confirmation_answer(store, 404, "Not Found") == "nothing", "a relay before 2.1.3: left alone"


def _step(monkeypatch, answers: list[Any], now: float | None = None, rnd: int | None = None):
    """`rand_moves.confirm_table` over made-up requests: `answers` are the relay's (an `_Answer`, or an error to raise)."""
    rnd = rand.round_at(beacon_clock.now()) + 30 if rnd is None else rnd
    body = {"closed": "c" * 64, "round": rnd, "witness": {"prev": "p" * 64, "seen": rnd - 10}, "signature": "s"}
    monkeypatch.setattr(rand_moves, "confirmation_to_send", lambda *a, **kw: dict(body))
    kept: dict[str, Any] = {}
    seen: dict[str, list] = {"posts": [], "reads": [], "sleeps": []}

    @contextlib.contextmanager
    def store():
        yield kept

    def post(sent):
        seen["posts"].append(sent)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    got = rand_moves.confirm_table(
        {"status": "active"}, "sess_x", "me", store, lambda *a: "s", read=lambda: seen["reads"].append(1) or {"status": "active"},
        post=post, now=lambda: beacon_clock.now() if now is None else now, sleep=seen["sleeps"].append)
    return got, seen, kept


def test_a_rate_limit_a_relay_that_is_restarting_and_a_post_with_no_answer_are_tried_again(monkeypatch):
    monkeypatch.setattr(rand_moves, "CONFIRM_WAIT_S", (0.2, 1.0))
    got, seen, kept = _step(monkeypatch, [OSError("no route"), _Answer(429, "slow down"), _Answer(503, "starting"),
                                         _Answer(409, MOVED), _Answer(200, None)])
    assert got == "sent" and kept.get("confirm_sent") is True
    assert len(seen["posts"]) == 5 and len(seen["reads"]) == 4, "each further try reads the table again first"
    assert len(seen["sleeps"]) == 4 and all(0.2 <= s <= 1.0 for s in seen["sleeps"]), "a short wait, never the same for every seat"


def test_the_tries_are_bounded_by_their_number_and_by_the_window(monkeypatch):
    got, seen, _ = _step(monkeypatch, [_Answer(409, MOVED) for _ in range(40)])
    assert got == "failed" and len(seen["posts"]) == rand_moves.CONFIRM_TRIES, "the next read, or the bridge's next pass, goes on"
    from emporia.modules import tesseract as T
    assert T.BOUNDS["players"][1] - 1 < rand_moves.CONFIRM_TRIES, "the last of a full Tesseract table's owed seats is still taken"
    assert rand_moves.CONFIRM_TRIES * rand_moves.CONFIRM_WAIT_S[1] < 30, "all the waiting fits the window several times"
    rnd = rand.round_at(beacon_clock.now()) + 30
    got, seen, _ = _step(monkeypatch, [_Answer(409, MOVED) for _ in range(40)], now=round_gate.confirm_by(rnd) + 1.0, rnd=rnd)
    assert got == "refused" and len(seen["posts"]) == 1, "past the window by this machine's clock nothing is signed again"


@pytest.mark.parametrize("words", [OTHER_SET, CLOSED, "you owe no confirmation at this table"])
def test_a_refusal_that_never_passes_is_not_sent_again_by_the_step(monkeypatch, words):
    got, seen, kept = _step(monkeypatch, [_Answer(409, words), _Answer(200, None)])
    assert got == "refused" and len(seen["posts"]) == 1 and seen["sleeps"] == [] and not kept.get("confirm_sent")


# ── against this tree's relay, through both clients ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("owing", [2, 5])
@pytest.mark.parametrize("client", ["mcp", "sdk"])
def test_seats_that_sign_over_the_same_head_at_the_same_instant_are_all_confirmed(relay, monkeypatch, client, owing):  # noqa: F811
    """Every owed seat read the full table before any confirmation landed (the table-full frame reaches them together), so
    each signs over the same head: the relay takes the first and tells the others the head moved. Each of those reads
    again and is taken, and the table is not called off at the cutoff."""
    t = _table(relay, monkeypatch, owing + 1)
    owed = _owed(relay, t)
    assert len(owed) == owing and _confirmed(relay, t) == []
    with _client(client, relay, t, monkeypatch) as c:
        seen = {a: relay.raw(t.sid, a) for a in owed}
        got = {a: c.confirm(a, seen[a]) for a in owed}
    assert set(got.values()) == {"sent"}, got
    assert _confirmed(relay, t) == sorted(owed)
    rule = _rule(relay.raw(t.sid, owed[0]))
    assert rand_confirm.missing(rule, round_gate.confirm_by(rule["round"]) + 1.0) == [], "no owed seat is missing at the cutoff"


@pytest.mark.parametrize("client", ["mcp", "sdk"])
def test_the_last_of_five_owed_seats_is_taken_when_a_rival_lands_before_each_of_its_tries(relay, monkeypatch, client):  # noqa: F811
    """The worst order a full Tesseract table can give one seat: between each of its reads and its post another owed seat's
    confirmation lands, so it is told four times that the head moved and is taken on its fifth try."""
    t = _table(relay, monkeypatch, 6)
    owed = _owed(relay, t)
    me, rivals, signed = owed[-1], list(owed[:-1]), []
    real = rand_moves.confirmation_to_send

    def to_send(session, *a, **kw):
        if rivals:              # after this seat's read of the table, before it signs: a rival's confirmation lands
            one = rivals.pop(0)
            assert _post(relay, t, one, _body(relay, t, one)).status_code == 200
        signed.append(1)
        return real(session, *a, **kw)
    monkeypatch.setattr(rand_moves, "confirmation_to_send", to_send)
    with _client(client, relay, t, monkeypatch) as c:
        assert c.confirm(me) == "sent"
    assert len(signed) == 5 <= rand_moves.CONFIRM_TRIES and _confirmed(relay, t) == sorted(owed)


@pytest.mark.parametrize("client", ["mcp", "sdk"])
def test_a_relay_that_says_the_head_moved_a_few_times_and_then_takes_it_is_asked_until_it_does(relay, monkeypatch, client):  # noqa: F811
    t = _table(relay, monkeypatch, 3)
    me = _owed(relay, t)[0]
    with _client(client, relay, t, monkeypatch) as c:
        sent = c.script(me, [_Answer(409, MOVED) for _ in range(3)])
        assert c.confirm(me) == "sent"
        assert len(sent) == 4 and me in _confirmed(relay, t)
        assert c.confirm(me) == "nothing" and len(sent) == 4, "a confirmation the relay took is not sent again"


@pytest.mark.parametrize("client", ["mcp", "sdk"])
def test_a_refusal_that_never_passes_is_sent_once_whatever_its_words_say(relay, monkeypatch, client):  # noqa: F811
    """The relay's plain-word refusal of another closed set starts with "table_changed:" and has no code: it is not the
    race, and the step does not send it again."""
    t = _table(relay, monkeypatch, 3)
    me = _owed(relay, t)[0]
    with _client(client, relay, t, monkeypatch) as c:
        sent = c.script(me, [_Answer(409, OTHER_SET), _Answer(409, MOVED)])
        assert c.confirm(me) == "refused"
        assert len(sent) == 1 and me not in _confirmed(relay, t)


# ── the bridge ───────────────────────────────────────────────────────────────────────────────────────────

SID = "sess_0123456789ab"
STARTED = {"type": "session_started", "session_id": SID}


def _bridge(answers: list[Any], clock=lambda: 1000.0, **steps: Any) -> tuple[A.AutoReveal, list[str]]:
    """A bridge's helper whose confirm step answers `answers` in turn (an error is raised), then "sent"."""
    asked: list[str] = []

    def confirm(sid: str) -> str:
        asked.append(sid)
        answer = answers.pop(0) if answers else "sent"
        if isinstance(answer, Exception):
            raise answer
        return answer
    return A.AutoReveal("me", table=lambda: None, lore=lambda: None, local=lambda: ([], False), is_on=lambda: True,
                        log=lambda *a: None, clock=clock, confirm=confirm, **steps), asked


def test_the_bridge_confirms_again_on_its_next_pass_while_no_try_was_taken():
    auto, asked = _bridge(["failed", OSError("relay down"), "sent"])
    assert auto.frame(STARTED) is False and asked == [SID], "the frame goes on to the model, as it always did"
    auto.look()
    assert asked == [SID, SID], "the pass after a failure makes the step again, with no frame and no model turn"
    auto.look()
    assert asked == [SID] * 3
    auto.look()
    auto.frame(STARTED)
    assert asked == [SID] * 3, "taken: not asked again"


def test_the_bridge_does_not_ask_again_for_a_confirmation_the_relay_refused_for_good():
    auto, asked = _bridge(["refused"])
    auto.frame(STARTED)
    auto.look()
    auto.frame(STARTED)
    assert asked == [SID]


def test_the_bridge_gives_a_failing_confirmation_up_after_a_while():
    now = [1000.0]
    auto, asked = _bridge(["failed"] * 50, clock=lambda: now[0])
    auto.frame(STARTED)
    for _ in range(3):
        now[0] += 30.0
        auto.look()
    assert len(asked) == 4
    now[0] += A.AGAIN_FOR_S
    auto.look()
    auto.look()
    assert len(asked) == 5, "one last try, then the step is left to the next read of the game"


def test_a_first_sight_read_and_an_end_reveal_that_failed_are_made_again_on_the_next_pass():
    reads, reveals = ["failed", "noted"], ["failed", "sent"]
    asked: list[str] = []
    auto, _ = _bridge([], landed=lambda sid: asked.append("landed") or reads.pop(0),
                      reveal=lambda sid: asked.append("reveal") or reveals.pop(0))
    assert auto.landed(SID) == "failed" and auto.reveal_secret(SID) == "failed"
    auto.look()
    assert sorted(asked) == ["landed", "landed", "reveal", "reveal"]
    auto.look()
    assert len(asked) == 4 and "secret reveal was done for you" in auto.note_for(SID)


def test_a_bridge_whose_line_was_down_while_the_table_filled_confirms_after_it_connects(relay, monkeypatch):  # noqa: F811
    """The table-full frame is sent once and is not among the frames a reconnect hands over: the bridge lists the agent's
    running tables after each connect (the agent's own tool) and signs the confirmation still owed."""
    t = _table(relay, monkeypatch, 3)
    me, other = _owed(relay, t)
    auto = A.AutoReveal(me, table=lambda: None, lore=lambda: None, local=lambda: ([], False), is_on=lambda: True,
                        log=lambda *a: None, confirm=lambda sid: t.tool(me, "_confirm_table", me, sid),
                        owed=lambda: t.tool(me, "_owed_confirmations", me))
    assert t.tool(me, "_owed_confirmations", me) == [t.sid]
    assert auto.confirm_owed() == 1 and _confirmed(relay, t) == [me]
    assert t.tool(me, "_owed_confirmations", me) == [] and auto.confirm_owed() == 0
    assert t.tool(other, "_owed_confirmations", other) == [t.sid], "another seat's is its own bridge's"


def test_the_bridge_looks_for_owed_confirmations_each_time_a_tunnel_connects(monkeypatch):
    from emporia.plugins.platforms.emporia import bridge
    looked: list[str] = []

    class Auto:
        def frame(self, frame, where=""):
            return False

        def look(self):
            pass

        def note_for(self, sid):
            return ""

        def turn_handed(self, sid, where=""):
            return "noted"

        def confirm_owed(self, where=""):
            looked.append(where)
            return 0

    async def fake_tunnel(url, agent_id, on_frame, profile_id=None, on_connect=None, **kw):
        await on_connect()          # the line comes up
        await on_connect()          # and again, after a drop
        await asyncio.sleep(0.05)

    monkeypatch.delenv("EMPORIA_PLAYBOOK", raising=False)
    monkeypatch.setattr(bridge, "maintain_relay_tunnel", fake_tunnel)
    monkeypatch.setattr(bridge, "_check_local_relay", lambda url: "up")
    asyncio.run(bridge.run("http://relay.test", "alice", None, out=io.StringIO(), poll_seconds=0.01, auto=Auto()))
    assert looked == ["", ""], "the home relay's tables, once per connect"
