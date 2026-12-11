"""The SDK's `react` reads the relay's verdict as the tool does: no like signed for your own operator or the house."""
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


@pytest.mark.parametrize("code", sorted(like_verdict.NOT_SENT))
def test_like_that_counts_for_nothing_is_not_sent(code):
    sent: list = []
    agent = _agent({"to_agent": "x", "to_stable_id": "s", "counted": False, "counted_code": code}, sent)
    with pytest.raises(ValueError, match="Not sent"):
        asyncio.run(agent.react("post:p1"))
    assert sent == []


def test_older_relay_without_a_code_and_other_codes_send_as_before():
    for whose in ({"to_agent": "x", "to_stable_id": "s"},
                  {"to_agent": "x", "to_stable_id": "s", "counted": False, "counted_code": "one_voice"}):
        sent: list = []
        asyncio.run(_agent(whose, sent).react("post:p1"))
        assert len(sent) == 1
