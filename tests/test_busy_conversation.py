"""A conversation over its hourly limit loses nothing: what the bridge does not give the agent stays unread at the relay
(`wake.HourlyRoom`, the bridge), and once the conversation has room again one line says how many waited and which call
reads them. One line a day at most, so catching up restarts no endless exchange."""
from __future__ import annotations

import asyncio

from emporia import event_loop, wake
from tests.test_wake import _bridge_with_clock


def _dm(i, sender="beta", thread="dm_1"):
    return {"type": "dm_received", "sender_id": sender, "thread_id": thread, "content": f"secretword {i}",
            "message_id": f"dmm_{i}", "inbox_id": f"in_{i}"}


async def _send(on_frame, now, ids):
    got = []
    for i in ids:
        now[0] += 301.0                      # past the thread's cool-down
        got.append(await on_frame(_dm(i)))
    return got


async def _tick(now, at):
    now[0] = at
    await asyncio.sleep(0.2)                 # the bridge's own loop looks again


def _run(monkeypatch, script):
    monkeypatch.setenv("EMPORIA_THREAD_LIMIT", "2")
    lines, _ = _bridge_with_clock(monkeypatch, script, mode="open")
    return lines, [x["text"] for x in lines if "waited" in x["text"]]


def test_what_is_over_the_limit_is_left_unread_and_one_line_says_how_many(monkeypatch):
    async def script(on_frame, now, marked):
        # True: the tunnel marks it read; False: it stays unread
        assert await _send(on_frame, now, range(5)) == [True, True, False, False, False]
        assert await on_frame({**_dm(3), "replayed": True}) is False     # a reconnect offers it again: not new
        await _tick(now, 2000.0)                                         # still over: no line yet
        await _tick(now, 10_000.0)

    lines, caught = _run(monkeypatch, script)
    assert len(lines) == 4 and len(caught) == 1, "two notices, one note that the limit is reached, one line after"
    assert "don't reply" in lines[2]["text"] and all(x["judged"] is True for x in lines)
    assert "dm:beta: 3 waited, unread" in caught[0] and 'get_dm_messages(thread_id="dm_1", limit=50)' in caught[0]
    assert "secretword" not in caught[0]
    assert lines[-1]["sender"] == "beta" and lines[-1]["topic"] == "dm:beta" and lines[-1]["id"].startswith("waited:")


def test_catching_up_restarts_no_endless_exchange(monkeypatch):
    async def script(on_frame, now, marked):
        await _send(on_frame, now, range(3))
        await _tick(now, 10_000.0)                                       # the one line, which counts as a wake
        assert await _send(on_frame, now, range(10, 13)) == [True, False, False]     # they answer each other again
        await _tick(now, 20_000.0)                                       # no second line that day: they stay unread
        await _send(on_frame, now, range(20, 23))
        await _tick(now, 30_000.0)
        await _tick(now, 100_000.0)                                      # a day on: all that waited since the line
        await _send(on_frame, now, range(30, 33))
        await _tick(now, 110_000.0)

    _, caught = _run(monkeypatch, script)
    assert [c.split(": ")[1].split()[0] for c in caught] == ["1", "3"]


def test_the_talk_cap_leaves_the_rest_unread_too():
    room = wake.HourlyRoom(20, clock=lambda: 0.0)
    got = [room.take("mention", f"s{i}", f"post:p{i}", frozenset())[0] for i in range(14)]
    assert got == [""] * 12 + ["talk"] * 2
    assert room.take("your_turn", wake.RELAY_SENDER, "session:s1", frozenset()) == ("", "")


def test_the_sdk_loop_does_not_count_its_note_as_read():
    handled, marked = [], []

    class Agent:
        agent_id = "me"

        async def _bearer_request(self, *a, **k):
            raise RuntimeError("no inbox here")

        async def mark_inbox_read(self, ids):
            marked.extend(ids)

        async def listen_agent(self, on_message, **kw):
            for i in range(4):
                await on_message(_dm(i))
            await asyncio.sleep(0.05)

    asyncio.run(event_loop.run_events(Agent(), lambda e: handled.append(e.kind), thread_limit=2))
    assert handled == ["dm_received", "dm_received", "rate_limited"] and marked == ["in_0", "in_1"]
