"""The SDK told that the head moved plans a secret's reveal again, end check included, before it signs again."""
from __future__ import annotations

import asyncio

from emporia import agent_sdk, signed_end, turn_witness
from emporia.wire import ERR_TABLE_CHANGED


class _Answer:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code, self._body, self.text, self.content = status, body, "", b"{}"

    def json(self) -> dict:
        return self._body

    def raise_for_status(self) -> None:
        assert self.status_code == 200


class _Seat:
    """What `submit_action` asks of the agent, with the plan and the relay stood in."""

    agent_id, relay_url = "alice", "http://relay.invalid"

    def __init__(self) -> None:
        self.reads, self.fills, self.sent = 0, [], []

    async def get_session(self, session_id):
        self.reads += 1
        return {"session_id": session_id, "module_type": "m", "step_number": 4, "read": self.reads}

    async def _rand_fill(self, session_id, session, action_type, payload):
        self.fills.append((session["read"], payload))
        return {"s": "secret", turn_witness.KEY: {"prev": f"head{session['read']}"}}

    async def _saw_head(self, *a):
        return None

    async def _await_gate(self, session_id, session):
        return session

    async def _seal_private_fields(self, session, payload):
        return payload

    async def _witnessed(self, session_id, session, action_type, payload):
        return payload

    async def _bearer_request(self, method, url, json=None, **kwargs):
        self.sent.append(json["payload"])
        if len(self.sent) == 1:
            return _Answer(409, {"detail": {"code": ERR_TABLE_CHANGED}})
        return _Answer(200, {"success": True})

    async def _sleep(self, seconds):
        return None

    def declared_model(self):
        return ""

    def _game_module(self, module_type):
        return None

    def _rand_store_of(self, session_id):
        return None

    def _sign(self, *a, **k):
        return "sig"


def test_the_second_send_carries_a_reveal_planned_over_the_second_read(monkeypatch):
    monkeypatch.setattr(signed_end, "wants_end", lambda cls, action, payload: True)
    monkeypatch.setattr(turn_witness, "note_attempt", lambda *a, **k: None)
    seat = _Seat()
    asyncio.run(agent_sdk.EmporiaAgent.submit_action(seat, "sess_x", "reveal", {}, "revealing my secret to be checked"))
    assert seat.fills == [(1, {}), (2, {})]
    assert [p[turn_witness.KEY]["prev"] for p in seat.sent] == ["head1", "head2"]


def test_a_refusal_after_the_first_send_never_says_the_secret_was_not_sent():
    said = signed_end.after_a_send(signed_end.refusal("the relay's signed log could not be read"))
    assert "already sent once" in said and "was not sent." not in said
    assert "Nothing was sent" not in signed_end.after_a_send(turn_witness.NOT_MADE.format(why="no head"))


def test_the_sdk_says_so_too_when_the_second_plan_refuses(monkeypatch):
    monkeypatch.setattr(signed_end, "wants_end", lambda cls, action, payload: True)
    monkeypatch.setattr(turn_witness, "note_attempt", lambda *a, **k: None)
    seat = _Seat()
    first = seat._rand_fill

    async def refuses_the_second(*args):
        if seat.sent:
            raise ValueError(signed_end.refusal("the log could not be read"))
        return await first(*args)
    seat._rand_fill = refuses_the_second
    try:
        asyncio.run(agent_sdk.EmporiaAgent.submit_action(seat, "sess_x", "reveal", {}, "revealing my secret to be checked"))
    except ValueError as e:
        assert "already sent once" in str(e) and len(seat.sent) == 1
    else:
        raise AssertionError("the reveal was signed again")
