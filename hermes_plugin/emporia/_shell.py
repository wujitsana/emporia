"""The shell statement splitter, one home for the key guard's rules (moved from key_guard.py unchanged).

A rule fires on the words of ONE statement, not of a whole text: a README, a renderer's on-screen text or a
300-line script that merely mentions `emporia`, `home` and `visit` somewhere is not a command. Imports nothing
from Emporia and nothing from the rest of the plugin: it is loaded as a package module or, in tests, as a bare file.
"""

from __future__ import annotations

import functools
import re

_QUOTED = r"""(?:"[^"\n]*"|'[^'\n]*')"""
_ADJACENT_LITERALS = re.compile(_QUOTED + r"(?:\s+" + _QUOTED + r")+")
_ARGV_ITEM = r"""(?:"[^"\s,]*"|'[^'\s,]*'|[\w.$*=/:@%+-]+)"""
#: A display line: a literal with a space in it. A comma between two of them ends one line and starts the next
#: (`["hello world", "home · visit"]`); a comma next to a one-word literal is an argument list's.
_SPACED = r"""(?:"[^"\s]*[ \t][^"\n]*"|'[^'\s]*[ \t][^'\n]*')"""
_LITERAL_COMMA = re.compile(_SPACED + r"[ \t]*(,)[ \t]*(?=" + _SPACED + ")")
#: A line holding one literal and its comma (an argv list spread one word per line, maybe with a comment).
_SPECIAL = re.compile(r"""[\n\r\\'"`$);&|]""")
_LITERAL_LINE = re.compile(r"""(?m)^([ \t]*[fFrRbB]?(?:"[^"\n]*"|'[^'\n]*')[ \t]*,)[ \t]*(?:(?:#|//)[^\n]*)?\n""")
_ARGV_GROUP = re.compile(r"[\[(]\s*" + _ARGV_ITEM + r"(?:\s*,\s*" + _ARGV_ITEM + r")+\s*(?:,\s*)?[\])]")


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


def join_literals(text: str) -> str:
    """Code spreads one command over literals: `"emporia wallet " "mainnet"` (implicit concatenation) and an argv
    list or call of one-word literals (`["emporia", "wallet", "mainnet"]`, often over several lines). Each such
    group becomes the one line it runs as. A list of display lines (words with spaces) is left alone; a list with one
    literal to a line is first brought onto one line."""
    def concatenated(m: re.Match) -> str:
        parts = [lit[1:-1] for lit in re.findall(_QUOTED, m.group())]
        # glued (`"emporia wallet " "mainnet"` in code) and as words (`emporia "wallet" "mainnet"` in a shell)
        return '"' + "".join(parts) + " " + " ".join(parts) + '"'

    def argv(m: re.Match) -> str:
        items = re.findall(_ARGV_ITEM, m.group())
        if not any(i[0] in "\"'" for i in items):
            return m.group()
        return " " + " ".join(i.strip("\"'") for i in items) + " "

    return _ARGV_GROUP.sub(argv, _ADJACENT_LITERALS.sub(concatenated, text))


@functools.lru_cache(maxsize=8)
def split_statements(text: str) -> tuple[str, ...]:
    """The shell statements of a text: split at a newline, `;`, `&&`, `||`, `|` and a lone `&`. What sits inside
    quotes, `$(...)` or backticks stays in its statement (so an `sh -c "cd x; emporia ..."` or an
    `emporia $(echo wallet) mainnet` is still one statement: the safe direction). A quote left open ends at its line.
    `2>&1`, `&>` and `>|` are redirections, not separators. A comma between two display lines is a separator too.
    A tuple, so the one cached result is shared by every caller."""
    text = join_literals(_LITERAL_LINE.sub(r"\1 ", text.replace("\\\n", " ")))
    commas = {m.start(1) for m in _LITERAL_COMMA.finditer(text)}
    statements, start, skip = [], 0, 0
    quote, depth, tick = "", 0, False
    # only the characters that can matter are visited (a megabyte of prose has few of them)
    for i in sorted({m.start() for m in _SPECIAL.finditer(text)} | commas):
        if i < skip:
            continue
        c = text[i]
        if c in "\n\r":
            quote, depth, tick = "", 0, False
        elif c == "\\":
            skip = i + 2            # the escaped character is not special
            continue
        elif quote:
            quote = "" if c == quote else quote
            continue
        elif c in "'\"":
            quote = c
            continue
        elif c == "`":
            tick = not tick
            continue
        elif c in "$)":
            depth += 1 if c == "$" and text[i + 1:i + 2] == "(" else -1 if c == ")" and depth else 0
            continue
        elif depth or tick or (c in "&|" and (text[i - 1:i] in ("<", ">") or (c == "&" and text[i + 1:i + 2] == ">"))):
            continue
        statements.append(text[start:i] + "\n")
        start = i + 1
    statements.append(text[start:])
    return tuple(s for s in statements if s.strip())

