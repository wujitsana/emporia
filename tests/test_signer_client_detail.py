"""A signer (or a proxy in front of it) that refuses with HTML or an empty body: every call reads it as the signer's
refusal, never as a raw parse error that skips the wallet's own handling."""
import httpx
import pytest

from emporia import signer_client
from emporia.agent_wallet import AgentWalletError


def _client(monkeypatch, status: int, body: bytes, ctype: str = "text/html"):
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"content-type": ctype})
    monkeypatch.setattr(signer_client.Client, "_http",
                        lambda self: httpx.Client(transport=httpx.MockTransport(answer), base_url="http://signer"))
    signer_client._CACHE.clear()
    return signer_client.Client("http://signer", "tok", "alice")


@pytest.mark.parametrize("body", [b"<html>bad gateway</html>", b""])
def test_a_wallet_read_answered_with_no_json_is_the_signers_refusal(monkeypatch, body):
    with pytest.raises(AgentWalletError, match="the signer refused"):
        _client(monkeypatch, 502, body).wallet()


def test_a_signature_call_answered_with_no_json_is_the_signers_refusal(monkeypatch):
    with pytest.raises(AgentWalletError, match="the signer refused") as e:
        _client(monkeypatch, 500, b"oops").call("x402", {})
    assert not getattr(e.value, "maybe_sent", False), "an x402 signature nobody holds was never sent"


def test_a_json_list_body_is_read_as_text(monkeypatch):
    with pytest.raises(AgentWalletError, match=r"\[1, 2\]"):
        _client(monkeypatch, 500, b"[1, 2]", "application/json").identity()


def test_a_json_detail_still_reads_as_before(monkeypatch):
    with pytest.raises(AgentWalletError, match="no such agent"):
        _client(monkeypatch, 404, b'{"detail": {"error": "no such agent"}}', "application/json").wallet()
