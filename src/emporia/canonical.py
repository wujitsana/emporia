"""Canonical JSON: sorted keys, no spaces. The one home of the three forms Emporia hashes and signs.

Seven modules each held a copy. They are three different functions (proved byte for byte on one corpus in
`tests/test_canonical.py`), so there are three here, not one: a signed or chained byte string must never change
because two copies were tidied into one.

* `canonical_lenient`: ASCII-escaped, and a value JSON cannot hold is written as `str(value)`. For
  `agreed` (the result of a game) and `game_export` (the referee body).
* `canonical_strict`: ASCII-escaped, and a value JSON cannot hold raises `TypeError`. For `commit_reveal`
  (a move's commitment), `pledges` and `translog` (the log's leaf bytes, which are this text UTF-8 encoded).
* `canonical_utf8`: strict, but a non-ASCII character is written as itself. For `room_post` (a post body) and
  `signer_backends` (a hosted wallet's request body).

They agree on any ASCII JSON value; they differ on a non-ASCII string (utf8 against the other two) and on a value
JSON cannot hold (lenient against the other two).
"""

from __future__ import annotations

import json
from typing import Any


def canonical_lenient(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def canonical_strict(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def canonical_utf8(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
