"""The home variable is read the same in the shape rule and the key rule: the two patterns are one pattern.

`key_guard_shape` is self-contained (no import of its siblings, so it loads as a package module or a bare file), so
`key_guard_hermes` keeps its own two patterns for `HOME` and `HERMES_HOME`; this test holds them equal on every form.
"""
from __future__ import annotations

import re

from tests import test_key_guard_shape as rows

FORMS = ("$X", "${X}", "${X:?}", "${X:?msg}", "${X:+$X}", "${X:-d}", "${X:=d}", "${X#/x}", "${X%/}", "${X/a/b}", "${X@Q}", "${!X}",
         "${X:-${Z}}", "$XY", "${XY}", "${Z}", "$Z")


def test_the_two_home_patterns_agree_on_every_form():
    guard = rows.load_guard("package")
    shape, hermes = guard._shape, guard._hermes
    for name, pattern in (("HOME", hermes._HOME_VAR), ("HERMES_HOME", hermes._HERMES_HOME_VAR)):
        mine = re.compile(shape.HOME_FORM_SOURCE.replace("(HOME|HERMES_HOME)", f"({name})"))
        for form in FORMS:
            text = "a/" + form.replace("X", name) + "/b"
            assert [m.group() for m in mine.finditer(text)] == [m.group() for m in pattern.finditer(text)], text
