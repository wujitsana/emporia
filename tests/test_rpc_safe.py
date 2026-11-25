"""rpc_safe: error text safe to hand to an agent (an RPC URL may carry a provider's key)."""
import httpx
import pytest

from emporia import rpc_safe


@pytest.mark.parametrize("text", [
    "POST https://eth-mainnet.example.io/v2/SECRETKEY123 failed",
    "https://user:pa55word@rpc.example.org:8545/path?apikey=SECRETKEY123&x=1",
    "wss://rpc.example.org/ws/SECRETKEY123",
    "ConnectError for 'http://127.0.0.1:8545/?token=SECRETKEY123'",
    'url="https://rpc.example.org/SECRETKEY123"',
])
def test_every_url_is_hidden_with_its_key(text):
    out = rpc_safe.redact(text)
    assert "SECRETKEY123" not in out and "pa55word" not in out and "://" not in out
    assert "<url>" in out


def test_the_words_around_a_url_stay_and_two_urls_are_both_hidden():
    out = rpc_safe.redact("primary https://a.example/KEY1 failed, fallback https://b.example/KEY2 timed out (code -32000)")
    assert out == "primary <url> failed, fallback <url> timed out (code -32000)"


def test_text_with_no_url_is_unchanged_and_non_strings_are_named():
    assert rpc_safe.redact("execution reverted: insufficient funds") == "execution reverted: insufficient funds"
    assert rpc_safe.redact(ValueError("bad nonce 7")) == "bad nonce 7"
    assert rpc_safe.redact(None) == "None"


def test_a_header_line_is_kept_whole_unless_it_holds_a_url():
    """redact works on URLs only: a header with no URL in it is not touched (callers do not pass headers here),
    one that names a URL loses the URL."""
    assert rpc_safe.redact("content-type: application/json") == "content-type: application/json"
    assert rpc_safe.redact("referer: https://rpc.example/KEY9") == "referer: <url>"


def test_describe_says_the_status_or_the_kind_never_the_url():
    request = httpx.Request("POST", "https://rpc.example/SECRETKEY123")
    status = httpx.HTTPStatusError("boom https://rpc.example/SECRETKEY123", request=request,
                                   response=httpx.Response(429, request=request))
    assert rpc_safe.describe(status) == "the RPC request failed (HTTP 429)"
    assert rpc_safe.describe(httpx.ConnectError("cannot reach https://rpc.example/SECRETKEY123")) == \
        "the RPC request failed (ConnectError)"
    assert rpc_safe.describe(RuntimeError("see https://rpc.example/SECRETKEY123")) == "RuntimeError: see <url>"
