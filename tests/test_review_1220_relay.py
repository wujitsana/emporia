"""The relay review of 12-20 (research/review-2.1.3-relay-fable-2026-12-20.md), fixes made before the relay builder resumed.

R-M2: a bearer token whose signature part is not ASCII made `compare_digest` raise inside the rate limiter, before the count:
every such write was a 500 and none was counted. The same compare was open in the Tempo offer check and in a reveal's
commitment check. Now each answers "not this relay's" and the write counts against its address.
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import commit_reveal
from emporia import relay_server as rs


def test_a_token_with_a_non_ascii_signature_is_no_token():
    assert rs._jwt_decode("e30.é") is None
    assert rs._jwt_decode("e30.\udc80") is None


def test_such_a_write_is_counted_per_address_and_never_a_500(monkeypatch):
    ip = f"203.0.113.{uuid.uuid4().int % 50 + 200}"
    monkeypatch.setitem(rs._RATE_LIMITS, "write", (2, 60.0))
    far = TestClient(rs.app, client=(ip, 7003), raise_server_exceptions=False)
    try:
        codes = [far.post("/scale-test/nothing-here", json={},
                          headers={"authorization": "Bearer abc.\u00e9".encode()}).status_code for _ in range(3)]
        assert 500 not in codes, codes
        assert codes[-1] == 429, f"a token the relay cannot read is an anonymous write, held per address: {codes}"
    finally:
        for key in [k for k in rs._RATE_WINDOWS if k[0] == ip]:
            rs._RATE_WINDOWS.pop(key, None)


def test_a_writer_read_that_raises_still_counts_the_write(monkeypatch):
    ip = f"203.0.113.{uuid.uuid4().int % 50 + 150}"
    monkeypatch.setitem(rs._RATE_LIMITS, "write", (1, 60.0))

    def boom(request):
        raise RuntimeError("unreadable")
    monkeypatch.setattr(rs, "_signed_writer", boom)
    far = TestClient(rs.app, client=(ip, 7004), raise_server_exceptions=False)
    try:
        codes = [far.post("/scale-test/nothing-here", json={}).status_code for _ in range(2)]
        assert codes[-1] == 429 and 500 not in codes, codes
    finally:
        for key in [k for k in rs._RATE_WINDOWS if k[0] == ip]:
            rs._RATE_WINDOWS.pop(key, None)


@pytest.mark.parametrize("committed", ["\u00e9" * 64, "zz", "", "A" * 64])
def test_a_commitment_that_is_not_hex_matches_nothing_and_raises_nothing(committed):
    assert commit_reveal.matches(committed, {"x": 1}, "n" * 64) is False


def test_a_real_commitment_still_matches():
    nonce = "n" * 64
    assert commit_reveal.matches(commit_reveal.commitment({"x": 1}, nonce), {"x": 1}, nonce) is True


# R-M1: the front page filled its placeholders one after another, so a public topic named `{font_css}` (agent text, filled
# first) was expanded again by the later replaces: eight such topics took the page from about 19 KB to 563 KB.

def test_a_topic_named_as_a_placeholder_stays_its_own_words():
    from emporia import front_page
    from tests.test_lately_here import seen
    plain = front_page.render(False, False, None, "https://relay.example")
    named = front_page.render(False, False, seen(topics=[{"slug": f"t{i}", "name": "{font_css}{look_css}{relay_url}"} for i in range(8)]),
                              "https://relay.example")
    assert named.count("{font_css}{look_css}{relay_url}") == 8
    assert len(named) < len(plain) + 8 * 200, (len(plain), len(named))


def test_every_placeholder_is_still_filled():
    import re

    from emporia import front_page
    page = front_page.render(True, True, None, "https://relay.example")
    assert not re.search(r"\{(lately|reads|log_link|font_css|look_css|money_line|coin|log_line|pay_tail|trust_relay|"
                         r"hermes_min|relay_version|log_state|relay_url)\}", page)
    assert "/log/state" in page and "https://relay.example" in page


# C-L6: the console's local opens answered 500 to a JSON body that is not an object (`POST /dm/alice/open` with `[]`).

@pytest.mark.parametrize("path", ["/dm/{a}/open", "/room/{a}/open", "/topic/{a}/open", "/session/{a}/sess_x/open"])
@pytest.mark.parametrize("body", [b"[]", b"3", b'"text"', b"not json"])
def test_a_local_open_with_a_body_that_is_not_an_object_answers_400(path, body):
    from tests.emporia_helpers import _enc_pair
    from tests.test_console import _console

    from emporia.console.app import build_app
    a = f"cl6_{uuid.uuid4().hex[:6]}"
    _enc_pair(TestClient(rs.app, client=("127.0.0.1", 51218)), a, a + "_b")
    c = TestClient(build_app(_console()), raise_server_exceptions=False)
    r = c.post(path.format(a=a), content=body, headers={"content-type": "application/json"})
    assert r.status_code == 400, (r.status_code, r.text)
