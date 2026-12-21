"""The relay and console review of 12-20, second file: the fixes the relay builder made (the first three are in
tests/test_review_1220_relay.py).

Review of C-L6 / R-M2: the console compared a cookie, a page secret and a link key from the browser with
`compare_digest` on `str`, which raises on text that is not ASCII: a 500 where the answer is "no".
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from emporia.console import app as console_app


def _token_console():
    from tests.test_console import _console
    return _console(session_token="k" * 8 + "-link")


def test_a_secret_that_is_not_ascii_is_a_wrong_secret_not_an_error():
    c = _token_console()
    assert console_app._authorized(c, {c.cookie_name: "\u00e9"}, "127.0.0.1:8090") is False
    assert console_app._authorized(c, {c.cookie_name: c.cookie_secret}, "127.0.0.1:8090", "\u00e9") is False
    assert console_app._authorized(c, {c.cookie_name: c.cookie_secret}, "127.0.0.1:8090", c.page_secret) is True


def test_a_link_key_that_is_not_ascii_answers_as_a_wrong_key():
    c = _token_console()
    web = TestClient(console_app.build_app(c), raise_server_exceptions=False, follow_redirects=False)
    r = web.get("/session", params={"key": "\u00e9\u00e9"})
    assert r.status_code < 500, r.status_code
    assert c.link_key is not None, "a wrong key does not use the link up"
