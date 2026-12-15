"""A `your_turn` reaches an SDK agent that is connected (`run_events`) within a bound, even across a drop or a lapsed token.

Why it came late (a 20-minute soak saw one five minutes late, an earlier spike three): the relay sends nothing to a
socket whose sign-in token ran out; it closes it at the next frame it would send, and that frame is stored in the
inbox but never delivered live. The Hermes bridge renews its token at 80% of its life and replays the inbox on every
connect. The SDK's `listen_agent` / `run_events` did neither, so the turn waited for the next reminder. Now the loop
renews and replays too."""
import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

from emporia import event_loop
from emporia.agent_sdk import EmporiaAgent

RELAY = "http://relay.invalid"
BOUND_S = 5.0


def _agent(name: str) -> EmporiaAgent:
    return EmporiaAgent(relay_url=RELAY, agent_id=name, public_key_hex="00" * 32)


def _turn(sid: str = "sess_a", inbox: str = "ibx_1") -> dict:
    return {"type": "your_turn", "session_id": sid, "module_type": "emporia:blotto:v2", "step_number": 3}


def _stored(frame: dict, inbox_id: str, ago_s: float, read: bool = False) -> dict:
    return {"inbox_id": inbox_id, "event_type": frame["type"], "payload": frame, "is_read": read,
            "created_at": (datetime.now(UTC) - timedelta(seconds=ago_s)).isoformat()}


class _Resp:
    status_code = 200

    def __init__(self, events):
        self._events = events

    def json(self):
        return {"events": self._events}


class _Socket:
    """A socket that is open and silent until it is closed (a token that lapsed: the relay sends it nothing)."""

    def __init__(self):
        self.closed = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        await self.closed.wait()
        return
        yield json.dumps({})        # (an async generator that ends when the socket is closed)

    async def close(self):
        self.closed.set()


def _wire(monkeypatch, agent, inbox_events, sockets, connects):
    async def args(path, caps=()):
        return "ws://fake" + path, None

    def connect(url, subprotocols=None):
        connects.append(time.monotonic())
        return sockets.pop(0) if sockets else (_ for _ in ()).throw(OSError("gone"))

    async def get(method, url, **kw):
        return _Resp(inbox_events())
    marked: list[str] = []

    async def mark(ids):
        marked.extend(ids)
        return {}
    monkeypatch.setattr(agent, "_ws_connect_args", args)
    monkeypatch.setattr(agent, "_bearer_request", get)
    monkeypatch.setattr(agent, "mark_inbox_read", mark)
    monkeypatch.setattr("emporia.agent_sdk.websockets.connect", connect)
    return marked


def test_a_turn_stored_while_the_line_was_down_reaches_the_handler_on_connect(monkeypatch):
    agent = _agent("replay_ag")
    frame = _turn()
    marked = _wire(monkeypatch, agent, lambda: [_stored(frame, "ibx_9", ago_s=20)], [_Socket()], [])
    got: list = []

    async def go():
        t = asyncio.create_task(agent.run_events(lambda ev: got.append(ev), kinds={"your_turn"}, retry_forever=True))
        started = time.monotonic()
        while not got and time.monotonic() - started < BOUND_S:
            await asyncio.sleep(0.01)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        await asyncio.sleep(0)
    asyncio.run(go())
    assert [e.kind for e in got] == ["your_turn"] and got[0].from_relay
    assert got[0].frame["session_id"] == "sess_a" and got[0].frame["inbox_id"] == "ibx_9"
    assert marked == ["ibx_9"], "a frame handed to the handler is read, so a later replay does not hand it over again"


def test_a_read_or_old_notice_is_not_replayed(monkeypatch):
    agent = _agent("replay_old")
    events = [_stored(_turn("s_read"), "ibx_r", 20, read=True), _stored(_turn("s_old"), "ibx_o", 4 * 3600)]
    _wire(monkeypatch, agent, lambda: events, [_Socket()], [])
    got: list = []

    async def go():
        t = asyncio.create_task(agent.run_events(lambda ev: got.append(ev), retry_forever=True))
        await asyncio.sleep(0.2)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert got == []


def test_the_loop_signs_in_again_before_the_token_lapses_and_reconnects_without_a_wait(monkeypatch):
    agent = _agent("renew_ag")
    first, second = _Socket(), _Socket()
    connects: list[float] = []
    agent._bearer_token, agent._bearer_exp = "tok", time.time() + 1.25      # renew_delay: 1 s (the floor)
    reminted = []

    async def remint():
        reminted.append(time.monotonic())
        agent._bearer_exp = time.time() + 3600
    monkeypatch.setattr(agent, "_invalidate_bearer_and_remint", remint)
    _wire(monkeypatch, agent, lambda: [], [first, second], connects)

    async def go():
        t = asyncio.create_task(agent.listen_agent(lambda m: None, retry_forever=True, initial_backoff=30.0))
        started = time.monotonic()
        while len(connects) < 2 and time.monotonic() - started < BOUND_S:
            await asyncio.sleep(0.01)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert len(connects) == 2 and first.closed.is_set() and reminted, "the first socket was closed for a new sign-in"
    assert connects[1] - connects[0] < BOUND_S, "no backoff wait between the renewal and the next connect"


def test_a_replayed_frame_is_not_handed_over_twice_when_it_also_came_live():
    loop = event_loop.EventLoop("me")
    live = {**_turn(), "inbox_id": "ibx_1"}
    assert loop.event_for(live) is not None
    assert loop.event_for({**live, "replayed": True}) is None


def test_a_socket_is_never_opened_on_a_token_about_to_lapse(monkeypatch):
    agent = _agent("floor_ag")
    agent._bearer_token, agent._bearer_exp = "old", time.time() + 100      # under the 10-minute floor
    calls = []

    async def remint():
        calls.append(1)
        agent._bearer_token, agent._bearer_exp = "new", time.time() + 3600
    monkeypatch.setattr(agent, "_invalidate_bearer_and_remint", remint)
    url, subs = asyncio.run(agent._ws_connect_args("/ws/agent/floor_ag"))
    assert calls == [1] and subs and any("new" in str(p) for p in subs)
