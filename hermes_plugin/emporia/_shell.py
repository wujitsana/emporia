"""Two builders of the patterns the key guard's files share (the statement splitter and the lead table moved to `shell_read`).

Imports nothing from Emporia and nothing from the rest of the plugin: it is loaded as a package module or, in tests, as a bare file.
"""

from __future__ import annotations

import importlib.util as _ilu
import sys as _sys
from pathlib import Path as _Path



def first_on_line(word: str, stop: str = r"\n") -> str:
    """A pattern for `word` that a search tries once a line: at the line's first `word` (`stop`: the characters that
    end a line, for a rule that reads one command of a line). For a rule of the shape "`word`, then something later
    on the same line". When the first `word` of a line has nothing after it, no later one has; a search that tries
    each `word` in turn reads the rest of the line once for each, which is quadratic in the `word`s on one line.
    `word` itself must not match across a line end. The key guard's files import it as `_first`: there is no second copy."""
    return rf"(?:^|(?<=[{stop}]))(?:(?!{word})[^{stop}])*+{word}"


def first_pair_on_line(a: str, b: str) -> str:
    """As `first_on_line`, for a word of two parts with spaces between them (`a\\s+b`), which may sit on two lines.
    The pair on one line is tried at the line's first one. A pair split over a line end is tried where it is: its
    second part starts a line, so there is one for a line and what follows it on that line is read once."""
    return "(?:" + first_on_line(rf"{a}[^\S\n]++{b}") + "|" + rf"{a}[^\S\n]*+\n\s*+{b})"











def sibling(here: str, name: str):
    """The plugin file `name` (no `.py`) that sits beside `here` (a file's `__file__`), loaded by path once and shared. For a file
    that is loaded as a bare file (tests, tools) and so has no package to import its neighbors from; the one loader every guard file uses."""
    key = f"emporia_{name}"
    if key not in _sys.modules:
        spec = _ilu.spec_from_file_location(key, _Path(here).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        _sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return _sys.modules[key]
