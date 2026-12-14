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


#: A backslash at the end of a line (any number of them: the old reading, kept so no spelling that was read before is let through).
_CONTINUATION = re.compile(r"\\\r?\n")


def line_readings(text: str) -> tuple[str, ...]:
    """The readings of `text` the guard cuts statements from: the text as the shell reads its lines, a backslash at a line's end
    joining the next line to it with nothing between (`h\\` newline `ermes` is `hermes`), and the same with a blank between (`hermes\\`
    newline `backup` is read as two words too: the careful direction). The one place a line is joined: the statement splitter, the
    compound reader and the Hermes reader all take their text through this. A text with no such line is its own one reading."""
    if "\\" not in text or not _CONTINUATION.search(text):
        return (text,)
    return tuple(dict.fromkeys((_CONTINUATION.sub("", text), _CONTINUATION.sub(" ", text))))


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


# -- the lead of a command -------------------------------------------------------------------------------------------
# What may stand before a statement's command word: assignments, shell keywords, an opening `(`, `{`, `!` or `$(`,
# and the usual launchers with their options (`sudo -u NAME`, `hermes -p NAME`, `python -m`, `uv run`, `env`,
# `timeout [options] DURATION`, `nice [-n N]`, `watch [options]`).
#
# It is read as a table of steps, never as one backtracking pattern. Written as one pattern, a word after an option
# reads two ways (`sudo -x -y`: `-y` an option, or `-x`'s argument; `sudo -u timeout 5`: `timeout` the user, or the
# next launcher), and a pattern engine tries the ways one after another: a run of 40 such words and then a word that
# does not fit took minutes inside `pre_tool_call` (catalog review of 2.1.2). No single reading can be picked ahead
# either: which one is right for `timeout` after a `sudo` option depends on everything that follows it. So `Lead`
# keeps every reading at once: a set of (place in the text, what was just read), each pair followed once. The work
# is the text's length times the size of this table, whatever the text holds, and a launcher added to the table
# cannot change that.
#
# An option's argument is a whole word that does not start with `-` (`sudo -u -x` is two options).
# tests/test_key_guard_linear_time.py holds the timing and compares `Lead` with the plain pattern.
ASSIGNED = r"""\w+=(?:[\w./:@%+,~-]*|"[^"$`\\]*"|'[^']*')"""
_ARG = r"""[\w.][\w.-]*+(?=\s)"""
_WORD = "word"                                           # the place where the next word of the lead starts
#: what was just read -> (what may come next, what it leaves). Each pattern takes whole words: one way to match.
_LEAD_STEPS = {name: [(re.compile(src), then) for src, then in steps] for name, steps in {
    _WORD: [
        (r"""(?:[({!]|\$\(|\w+=\$\()\s*+""", _WORD),
        (r"""(?:if|then|else|elif|do|while|until|time|exec|nohup|command|env\b|uv\s+run|python[\d.]*+(?:\s+-m(?=\s))?+)\s++""", _WORD),
        (ASSIGNED + r"""\s++""", _WORD),
        (r"""(?:sudo)(?=\s)""", "as user"), (r"""hermes(?=\s)""", "hermes"), (r"""timeout(?=\s)""", "timeout"),
        (r"""nice(?=\s)""", "nice"), (r"""watch(?=\s)""", "watch"),
    ],
    # `sudo`, or an option's argument: the next word of the lead, or an option
    "as user": [(r"""\s++""", _WORD), (r"""\s+-\w++(?=\s)""", "as-user option")],
    # a `sudo` option: the same, or its argument
    "as-user option": [(r"""\s++""", _WORD), (r"""\s+-\w++(?=\s)""", "as-user option"), (r"""\s+""" + _ARG, "as user")],
    "hermes": [(r"""\s++""", _WORD), (r"""\s+(?:-p|--profile)(?:=|\s+)""" + _ARG, "hermes")],
    # `timeout`: options (`-k` and `-s` with or without an argument), then its duration, which it must have
    "timeout": [(r"""\s+-[ks]\s+[\w.+]++(?=\s)""", "timeout"), (r"""\s+--?[\w-]++(?:=[\w.+]++)?+(?=\s)""", "timeout"),
                (r"""\s+[\d.]++[smhd]?+\s++""", _WORD)],
    "nice": [(r"""\s++""", _WORD), (r"""\s+(?:-n\s*+-?\d++|--adjustment=-?\d++|-\d++)\s++""", _WORD)],
    "watch": [(r"""\s++""", _WORD), (r"""\s+-n\s*+[\d.]++(?=\s)""", "watch"), (r"""\s+--interval=[\d.]++(?=\s)""", "watch"),
              (r"""\s+-[a-z]++(?=\s)""", "watch"), (r"""\s+--[a-z-]++(?=\s)""", "watch")],
}.items()}
_LEAD_START = re.compile(r"\s*+")


class Lead:
    """A command's lead and then `tail` (a pattern with no space in it: a path to the binary, a `$VAR`).
    `fullmatch(text, pos, endpos)` answers as a compiled pattern's would, with True or False, in linear time."""

    def __init__(self, tail: str):
        self._tail = re.compile(tail)

    def fullmatch(self, text: str, pos: int = 0, endpos: int | None = None) -> bool:
        end = len(text) if endpos is None else min(endpos, len(text))
        last = end                                       # the tail holds no space: it starts in the last word
        while last > pos and not text[last - 1].isspace():
            last -= 1
        todo, seen = [(_LEAD_START.match(text, pos, end).end(), _WORD)], set()
        while todo:
            at = todo.pop()
            if at in seen:
                continue
            seen.add(at)
            place, read = at
            if read is _WORD and place >= last and self._tail.fullmatch(text, place, end):
                return True
            for pattern, then in _LEAD_STEPS[read]:
                m = pattern.match(text, place, end)
                if m:
                    todo.append((m.end(), then))
        return False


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
    """The shell statements of a text (`_split_statements`), of each reading of its continued lines (`line_readings`)."""
    return tuple(dict.fromkeys(s for reading in line_readings(text) for s in _split_statements(reading)))


def _split_statements(text: str) -> tuple[str, ...]:
    """The shell statements of a text: split at a newline, `;`, `&&`, `||`, `|` and a lone `&`. What sits inside
    quotes, `$(...)` or backticks stays in its statement (so an `sh -c "cd x; emporia ..."` or an
    `emporia $(echo wallet) mainnet` is still one statement: the safe direction). A quote left open ends at its line.
    `2>&1`, `&>` and `>|` are redirections, not separators. A comma between two display lines is a separator too.
    A tuple, so the one cached result is shared by every caller."""
    text = join_literals(_LITERAL_LINE.sub(r"\1 ", text))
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

