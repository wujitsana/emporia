"""The bridge signs in again before its token runs out: the relay sends nothing to a socket whose token has."""
from __future__ import annotations

import asyncio
import contextlib
import json
from unittest.mock import patch

from emporia.agent_sdk import EmporiaAgent
from emporia.plugins.platforms.emporia import tunnel


def test_renew_delay_is_a_share_of_the_remaining_life():
    assert tunnel.renew_delay(1000 + 3600, 1000) == 2880
    assert tunnel.renew_delay(1000 + 600, 1000) == 480
    assert tunnel.renew_delay(0, 1000) == tunnel.DEFAULT_TOKEN_LIFE * tunnel.RENEW_FRACTION    # unknown life
    assert tunnel.renew_delay(900, 1000) == tunnel.DEFAULT_TOKEN_LIFE * tunnel.RENEW_FRACTION  # already past
    assert tunnel.renew_delay(1000.5, 1000) == 1.0                                              # never a spin


class _Clock:
    def __init__(self):
        self.t = 10_000.0

    def __call__(self):
        return self.t


def _run_tunnel(*, token_life, scripts, clock, seconds=0.3, wait_for=None):
    """Run the tunnel against fake sockets. `scripts`: per connection, the frames recv returns before it waits."""
    connects: list[list[str]] = []
    minted = iter(f"tok_{i}" for i in range(1, 50))
    remints: list[float] = []
    got: list[dict] = []

    class WS:
        def __init__(self, script):
            self.script = list(script)

        async def recv(self):
            if self.script:
                return json.dumps(self.script.pop(0))
            await asyncio.sleep(3600)

    class Connect:
        n = 0

        def __init__(self, url, **kw):
            connects.append(kw["subprotocols"])
            self.ws = WS(scripts[min(Connect.n, len(scripts) - 1)])
            Connect.n += 1

        async def __aenter__(self):
            return self.ws

        async def __aexit__(self, *a):
            return False

    async def mint(self):
        if not self._bearer_token:
            self._bearer_token = next(minted)
            self._bearer_exp = clock() + token_life
        return self._bearer_token

    async def remint(self):
        remints.append(clock())
        self._bearer_token = None
        await mint(self)

    async def on_frame(frame):
        got.append(frame)
        return False

    async def no_missed(*a):
        return []

    async def go():
        with patch("websockets.connect", Connect), patch.object(EmporiaAgent, "_mint_bearer", mint), \
                patch.object(EmporiaAgent, "_invalidate_bearer_and_remint", remint), \
                patch.object(tunnel, "_missed_turns", no_missed):
            task = asyncio.create_task(tunnel.maintain_relay_tunnel(
                "http://relay.example", "renew_agent", on_frame, initial_backoff=0.01, max_backoff=0.01, clock=clock))
            await asyncio.sleep(seconds)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    if wait_for:
        with patch("asyncio.wait_for", wait_for):
            asyncio.run(go())
    else:
        asyncio.run(go())
    return connects, remints, got


def test_no_time_passing_keeps_the_first_socket():
    connects, remints, got = _run_tunnel(token_life=3600, clock=_Clock(), scripts=[[]])
    assert len(connects) == 1 and remints == []


def test_the_socket_is_reopened_with_a_new_token_when_the_clock_reaches_80_percent_of_its_life():
    clock = _Clock()
    real = asyncio.wait_for

    async def jump(aw, timeout):
        if timeout > 1000:               # the wait for a frame ends at its deadline, on the injected clock
            clock.t += timeout
            aw.close()
            await asyncio.sleep(0.05)    # one renewal per 50 ms, not a spin
            raise TimeoutError
        return await real(aw, timeout)

    connects, remints, got = _run_tunnel(token_life=3600, clock=clock, scripts=[[]], wait_for=jump)
    assert len(connects) >= 2
    assert connects[0] == ["emporia.v1", "emporia.token.tok_1"]
    assert connects[1] == ["emporia.v1", "emporia.token.tok_2"]        # a fresh sign-in, not the old token
    assert abs(remints[0] - (10_000 + 2880)) < 1                        # at 80% of the hour


def test_a_frame_before_the_renewal_is_handed_over():
    frame = {"type": "post_reply", "post_id": "p1", "inbox_id": "ibx_1"}
    connects, remints, got = _run_tunnel(token_life=3600, clock=_Clock(), scripts=[[frame]])
    assert got == [frame]


def test_a_kept_token_nearly_out_is_replaced_before_the_socket_opens():
    connects, remints, got = _run_tunnel(token_life=100, clock=_Clock(), scripts=[[]])
    assert remints, "a token with under ten minutes left must be signed in again first"
    assert connects[0] == ["emporia.v1", "emporia.token.tok_2"]


def test_the_old_tunnels_end_leaves_the_new_ones_read_marks_alone(monkeypatch):
    """`hermes pause` and `resume`: one set of read marks, two tunnels. The old one ends after the new one took over."""
    monkeypatch.setattr(tunnel, "_READ_MARKS", {})
    monkeypatch.setattr(tunnel, "_marks_file", lambda *a: None)
    url, newer = "http://relay.example", object()

    async def never(self):
        await asyncio.sleep(3600)

    async def go():
        with patch.object(EmporiaAgent, "_mint_bearer", never):
            old = asyncio.create_task(tunnel.maintain_relay_tunnel(url, "renew_agent", None))
            await asyncio.sleep(0.05)
            marks = tunnel.read_marks(url, "renew_agent")
            marks.agent = newer
            old.cancel()
            await old
        assert marks.agent is newer

    asyncio.run(go())
