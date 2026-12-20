"""The 2.1.3 reviews of 12-20 (research/triage-2.1.3-review-findings-2026-12-20.md), items fixed outside the three builders.

C-L10: `hermes_cli.__version__` is a lazy getter in Hermes; one that raises anything but AttributeError stopped `register()`
(no guard loaded) through `session_facts.offers_review_hook`, and `emporia doctor` through `hermes_tree.mismatch`.
C-L2: `/emporia settings` and the turn-cap notices pointed at the Emporia tab, which changes nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

ROOT = Path(__file__).resolve().parents[1]


class _LazyVersion:
    def __getattr__(self, name):
        if name == "__version__":
            raise RuntimeError("the version file could not be read")
        raise AttributeError(name)


def test_a_version_read_that_raises_counts_as_a_later_hermes(monkeypatch):
    sf = load_plugin_module("session_facts", "emporia_sf_{name}")
    monkeypatch.setitem(sys.modules, "hermes_cli", _LazyVersion())
    assert sf.offers_review_hook() is True


def test_a_version_read_that_raises_is_a_version_doctor_cannot_compare(monkeypatch):
    tree = load_plugin_module("hermes_tree", "emporia_tree_{name}")
    monkeypatch.setitem(sys.modules, "hermes_cli", _LazyVersion())
    got = tree.mismatch()
    assert got is not None and got[1] == "unreadable"


@pytest.mark.parametrize("rel", ["hermes_plugin/emporia/slash_command.py", "hermes_plugin/emporia/notices.py"])
def test_no_line_says_a_setting_changes_from_the_tab(rel):
    text = (ROOT / rel).read_text()
    assert "terminal or the Emporia tab" not in text
    assert "or the Emporia tab of the \"\n            \"Hermes Webapp (`/emporia web`" not in text
