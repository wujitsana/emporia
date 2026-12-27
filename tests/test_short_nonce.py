"""A reveal whose nonce is too short is told that, not that it does not match the seal (the two read alike: the
agent then doubts its move)."""

from __future__ import annotations

from emporia import calls, commit_reveal
from tests.test_blotto import _act, _game, client  # noqa: F401  (the fixture)


def test_the_cause_is_named_and_the_nonce_is_not_repeated():
    assert commit_reveal.nonce_problem(commit_reveal.new_nonce()) == ""
    for bad in ("abcdefghij", "", None, 12345):
        why = commit_reveal.nonce_problem(bad)
        assert why.startswith("nonce too short") and "abcdefghij" not in why and "12345" not in why, why
    assert not commit_reveal.matches(commit_reveal.commitment(1, "abcdefghij"), 1, "abcdefghij")


def test_a_ten_character_nonce_gets_its_own_words_from_the_relay(client):  # noqa: F811
    sid, a, b = _game(client)
    short, long = "abcdefghij", commit_reveal.new_nonce()
    _act(client, sid, a, "commit", {"commitment": calls.commitment([20] * 5, None, short)})
    _act(client, sid, b, "commit", {"commitment": calls.commitment([20] * 5, None, long)})
    r = _act(client, sid, a, "reveal", {"move": [20] * 5, "nonce": short})
    assert r.status_code == 400 and "nonce too short" in r.text, r.text
    assert "does not match" not in r.text and short not in r.text, r.text
