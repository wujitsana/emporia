"""`emporia relay status` names a newer release: the public list is read only when a person runs it."""

from __future__ import annotations

import argparse

import pytest

from emporia import release_source
from emporia.cli import relay, relay_lifecycle

ENTRY = '{"latest": {"version": "%s", "sha": "%s", "tree": "%s", "oldest_supported": "2.1.2"}}'


def _list(version: str) -> str:
    return ENTRY % (version, "a" * 40, "b" * 40)


@pytest.fixture
def status(monkeypatch, capsys):
    """Run `relay status` against a relay of version 2.1.4; returns (the output, the addresses read)."""
    read: list[str] = []
    monkeypatch.setattr(relay, "health", lambda **_k: {"version": "2.1.4"})
    monkeypatch.setattr(relay, "previous_release_line", lambda: "")
    monkeypatch.setattr(relay, "_say_problems", lambda _h: None)

    def go(answer, *, person=True, url="https://relay.example", found=""):
        def fetch(address, timeout=20.0):
            read.append(address)
            if answer is None:
                raise release_source.NoRelease("down")
            return answer
        monkeypatch.setattr(release_source, "fetch_text", fetch)
        monkeypatch.setattr(relay, "_persons_terminal", lambda: person)
        monkeypatch.setattr(relay, "relay_url", lambda: url)
        monkeypatch.setattr(relay_lifecycle, "_hosted_relay", lambda: (found, None))
        rc = relay.cmd_relay(argparse.Namespace(action="status"))
        return rc, capsys.readouterr().out
    go.read = read
    return go


def test_a_newer_release_is_named(status):
    rc, out = status(_list("2.1.5"))
    assert rc == 0 and "release 2.1.5 is newer than this relay's 2.1.4; its operator: " in out
    assert "docs/update-your-relay.md" in out and status.read == [release_source.RELEASES_URL]


@pytest.mark.parametrize("found, says", [("pinned", "update: sh relay-update.sh --check:"),
                                         ("service", "update: sh relay-update.sh --layout service --check:"),
                                         ("checkout", "built from a local checkout"),
                                         ("local", "stop, upgrade and start the relay")])
def test_the_command_is_the_one_for_this_machines_layout(status, found, says):
    assert says in status(_list("2.1.5"), url="http://127.0.0.1:8088", found=found)[1]
    assert "its operator" in status(_list("2.1.5"), found=found)[1]          # a relay elsewhere: nothing here says how


@pytest.mark.parametrize("version", ["2.1.4", "2.1.3"])
def test_nothing_is_said_when_there_is_nothing_newer(status, version):
    assert "release" not in status(_list(version))[1]


def test_a_list_that_cannot_be_read_is_a_few_words_and_no_error(status):
    rc, out = status(None)
    assert rc == 0 and "release list not read" in out


def test_without_a_persons_terminal_nothing_is_read(status):
    rc, out = status(_list("2.1.5"), person=False)
    assert rc == 0 and status.read == [] and "release" not in out
