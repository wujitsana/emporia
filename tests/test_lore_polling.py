"""The bridge asks about the Lore only while a window it can act in is open, then sleeps until the relay's next one."""
from __future__ import annotations

import logging

from emporia import autoreveal as A
from emporia import lore_client
from emporia.plugins.platforms.emporia import bridge

NOW = 1_000_000.0
WINDOWS = {"write": [NOW - 900, NOW - 100], "open": [NOW - 100, NOW + 5000], "pick": [NOW + 5000, NOW + 9000],
           "count": [NOW + 9000, NOW + 13000]}


def test_next_check_in_follows_the_relays_windows():
    d = {"now": NOW, "windows": {**WINDOWS, "open": [NOW + 700, NOW + 5000]}}
    assert lore_client.next_check_in(d) == 700                                   # until Open starts
    assert lore_client.next_check_in({"now": NOW, "windows": WINDOWS}) == 3600   # inside Open, nothing to send: capped
    late = {"now": NOW + 20000, "windows": WINDOWS}
    assert lore_client.next_check_in(late) == lore_client.IDLE_CHECK_SECONDS     # the chapter is over
    assert lore_client.next_check_in({}) == lore_client.IDLE_CHECK_SECONDS
    assert lore_client.next_check_in({"now": True, "windows": WINDOWS}) == lore_client.IDLE_CHECK_SECONDS
    assert lore_client.next_check_in({"now": NOW, "windows": {"open": [NOW + 1, NOW + 5]}}) == 30    # never a spin


def test_the_wait_before_a_later_window_is_never_longer_than_an_hour():
    d = {"now": NOW + 5100, "windows": WINDOWS}      # Count starts in 3900 s
    assert lore_client.next_check_in(d) == 3600


class Book:
    def __init__(self, check):
        self.check, self.asked = check, 0

    def auto_check(self):
        self.asked += 1
        return self.check

    def reveal(self, chapter=None, kind=None):  # pragma: no cover - never due here
        raise AssertionError


class Clock:
    t = NOW

    def __call__(self):
        return self.t


def _auto(book, clock):
    return A.AutoReveal("alice", table=lambda: None, lore=lambda: book, local=lambda: ([], True),
                        is_on=lambda: True, sleep=lambda s: None, log=lambda *a: None, clock=clock)


def test_after_one_look_the_bridge_waits_until_the_next_window_the_relay_names():
    clock, book = Clock(), Book({"go": False, "next_in": 1800})
    a = _auto(book, clock)
    for _ in range(50):                      # the bridge's pass runs every 30 s
        a.look()
        clock.t += 30
        if clock.t - NOW >= 1800:
            break
    assert book.asked == 1                   # not 60 requests
    clock.t = NOW + 1801
    a.look()
    assert book.asked == 2


def test_no_wait_when_the_relay_gave_none_so_a_failed_read_is_asked_again():
    clock, book = Clock(), Book({"go": False})
    a = _auto(book, clock)
    a.look()
    clock.t += 30
    a.look()
    assert book.asked == 2


def test_the_rest_is_kept_per_relay_tag():
    clock, book = Clock(), Book({"go": False, "next_in": 600})
    a = _auto(book, clock)
    a.lore()
    a.lore()
    assert book.asked == 1
    a._lore_rest.clear()
    a.lore()
    assert book.asked == 2


def test_the_http_client_logs_only_warnings():
    log = logging.getLogger("httpx")
    log.setLevel(logging.INFO)
    bridge.quiet_http_logs()
    assert not log.isEnabledFor(logging.INFO) and log.isEnabledFor(logging.WARNING)
    assert logging.getLogger("httpcore").level == logging.WARNING
