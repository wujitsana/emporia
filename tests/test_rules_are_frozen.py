"""A game version's starting rules are frozen once a release carried it (B-VERIFY-11).

A record names only the settings its creator chose; the rest are the game's defaults. The record check computes the
starting state again and FAILS a stored rule that differs, so a changed default would call every honest older game of
that version forged: Tesseract v2's move limit went from 600 to 300 s before its first release, and ten honest test
games then read "a rule was changed". `fixtures/frozen_rules.json` holds each game's rules under plain settings.

A difference here for a version a release already carries: give the game a new version, never edit the row. A game or
version no release carries yet: write the file again with `python tests/test_rules_are_frozen.py`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from emporia import game_settings
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules

FROZEN = Path(__file__).parent / "fixtures" / "frozen_rules.json"
#: Games no release has carried: their rules may still change (and the file with them) until the tag.
UNRELEASED = {"emporia:spillway:v2", "emporia:tesseract:v2"}


def rules() -> dict[str, dict[str, Any]]:
    load_bundled_modules()
    out: dict[str, dict[str, Any]] = {}
    for name, cls in sorted(MODULE_REGISTRY.items()):
        if not cls.__module__.startswith("emporia.modules."):      # a game another test registered is not ours
            continue
        n = max(2, getattr(cls, "MIN_PARTICIPANTS", 2))
        players = [f"p{i}" for i in range(n)]
        commits = {p: {"hash": f"{i + 1:02x}" * 32, "beacon_round": 5000 + i, "seat": i, "stable_id": f"s{i}",
                       "at": "2026-01-01T00:00:00+00:00", "signature": "x"} for i, p in enumerate(players)}
        config = {"rand": {"scope": "sess_x", "commits": commits}} if getattr(cls, "USES_RAND", False) else {}
        start = game_settings._start_data(cls(), players, config)
        if start is None:
            continue
        out[name] = {k: v for k, v in sorted(start.items()) if k not in game_settings.EXCLUDED
                     and isinstance(v, (bool, int, float)) and game_settings._is_setting(cls(), players, config, k, v, v)}
    return out


def test_no_released_game_changes_a_rule_a_record_does_not_name():
    frozen, now = json.loads(FROZEN.read_text(encoding="utf-8")), rules()
    for name, want in frozen.items():
        assert now.get(name) == want, (f"{name}: a rule under plain settings changed. Older honest games of this version "
                                       "would read as forged: " + ("write the file again (no release carries it)"
                                                                   if name in UNRELEASED else "give the game a new version"))
    assert set(now) == set(frozen), "a game without a row: write the file again (see the module docstring)"


if __name__ == "__main__":
    FROZEN.write_text(json.dumps(rules(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
