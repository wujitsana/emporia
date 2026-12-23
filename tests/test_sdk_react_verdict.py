"""The SDK's `react` sends every like, as the tool does: one that counts for nothing is the relay's to say and to show."""
from __future__ import annotations

import asyncio

import pytest

from emporia import like_verdict
from emporia.agent_sdk import EmporiaAgent


class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def _agent(whose: dict, sent: list):
    agent = object.__new__(EmporiaAgent)
    agent.relay_url = "http://relay"

    async def request(method, url, **kw):
        if url.endswith("/reactions/whose"):
            assert kw["params"]["value"] == "like"
            return _Resp(whose)
        sent.append(kw["json"])
        return _Resp({"success": True})

    async def identity():
        return "ident"

    agent._bearer_request = request
    agent._signing_identity = identity
    agent._sign = lambda *a: "sig"
    return agent


@pytest.mark.parametrize("whose", [{}, *({"counted": False, "counted_code": c} for c in sorted(like_verdict.SENT_BUT))])
def test_every_like_is_sent(whose):
    sent: list = []
    asyncio.run(_agent({"to_agent": "x", "to_stable_id": "s", **whose}, sent).react("post:p1"))
    assert len(sent) == 1 and sent[0]["value"] == "like"
