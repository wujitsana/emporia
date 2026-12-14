"""Two builders of the patterns the key guard's files share (the statement splitter and the lead table moved to `shell_read`).

Imports nothing from Emporia and nothing from the rest of the plugin: it is loaded as a package module or, in tests, as a bare file.
"""

from __future__ import annotations



def first_on_line(word: str, stop: str = r"\n") -> str:
    """A pattern for `word` that a search tries once a line: at the line's first `word` (`stop`: the characters that
    end a line, for a rule that reads one command of a line). For a rule of the shape "`word`, then something later
    on the same line". When the first `word` of a line has nothing after it, no later one has; a search that tries
    each `word` in turn reads the rest of the line once for each, which is quadratic in the `word`s on one line.
    `word` itself must not match across a line end. key_guard_names.py and key_guard_hermes.py, which import
    nothing, hold the same text as `_first` (tests/test_key_guard_linear_time.py compares them)."""
    return rf"(?:^|(?<=[{stop}]))(?:(?!{word})[^{stop}])*+{word}"


def first_pair_on_line(a: str, b: str) -> str:
    """As `first_on_line`, for a word of two parts with spaces between them (`a\\s+b`), which may sit on two lines.
    The pair on one line is tried at the line's first one. A pair split over a line end is tried where it is: its
    second part starts a line, so there is one for a line and what follows it on that line is read once."""
    return "(?:" + first_on_line(rf"{a}[^\S\n]++{b}") + "|" + rf"{a}[^\S\n]*+\n\s*+{b})"









