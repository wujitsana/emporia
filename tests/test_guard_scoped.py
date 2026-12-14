"""rel-arch-r: the guard's configuration is one call's (`core.scoped`), and the files the runtime shares with the plugin are
loaded once (`core.shared`). The seam an always-on harness serving turns of different kinds needs (review, Pi harness)."""
from __future__ import annotations

import threading
import time

from emporia import autonomy_writes
from emporia.guard import core


def test_calls_that_interleave_are_each_judged_with_their_own_configuration():
    rules = core.load()
    seen: list[tuple[bool, bool]] = []

    def work(kind: str, unattended: bool) -> None:
        for _ in range(100):
            with core.scoped(rules, home="/x/" + kind, rows=[], unattended=unattended):
                time.sleep(0.0003)                       # the other thread runs here, were calls not taking turns
                seen.append((rules.key_guard._no_person("", "") is unattended, str(rules.common.HOME()) == "/x/" + kind))
    threads = [threading.Thread(target=work, args=a) for a in (("a", True), ("b", False))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(seen) == 200 and all(a and b for a, b in seen)


def test_the_rules_state_is_put_back_after_a_call():
    rules = core.load()
    before = (rules.common.HOME, rules.key_guard.PLACE_ROWS, rules.key_guard._no_person)
    try:
        with core.scoped(rules, home="/x/a", rows=[{"place": "x"}], unattended=True):
            raise RuntimeError("a rule failed")
    except RuntimeError:
        pass
    assert (rules.common.HOME, rules.key_guard.PLACE_ROWS, rules.key_guard._no_person) == before


def test_the_sealed_text_switch_is_read_one_way_in_every_place(monkeypatch):
    """The hook (`desktop_guard`), the server (`autonomy_writes`) and the neutral guard share one name and one reading."""
    rules = core.load()
    rule = core.shared("sealed_rule")
    assert rules.desktop_guard.SEALED_SETTING == autonomy_writes.SETTING == rule.SETTING
    for value, lifted in ((" OPEN ", True), ("open", True), ("on", False), ("1", False), ("", False)):
        assert rule.lifted(value) is lifted
        monkeypatch.setenv(rule.SETTING, value)
        assert autonomy_writes.outflow_open() is lifted
