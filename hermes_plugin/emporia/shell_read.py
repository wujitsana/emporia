"""The one reader of shell text for the key guard family (design 2.1.4, slice S2).

Every cut of a shell text into statements, words and spellings lives here; the rules read what this module gives
them and never tokenize shell text themselves (`tests/test_guard_shell_read.py` holds that as a test). Moved from
`key_guard_shape` (the lexer and the commands of a compound text), `_shell` (statements as text, the lead of a
command), `key_guard_hermes` (a statement's words) and `key_guard` (the spellings of a text).

* `lex`, `readings`: the words and operators of a text, with and without extended glob groups.
* `parse`: the same text as a tree (statements, words with their parts, redirects, here-document bodies).
* `command_statements`, `split_statements`, `words`, `unquoted`, `spellings`, `path_spellings`: what the rules ask for.

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file). Its source holds no literal
backquote and no literal command substitution opener (Hermes's install scan reads one in a source file as a
subshell): `TICK` is the one spelling. Linear time, with the budgets of `key_guard_shape` kept.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import re
import shlex

MAX_TEXT = 65536        # characters of one text read word by word
MAX_DEPTH = 3           # a quoted word that is itself a command line or code is read again, this deep
_TICK = "\x60"          # a backquote (spelled so: Hermes's install scan reads one in a source file as a subshell)
TICK = _TICK


# -- the shell's words --------------------------------------------------------------------------------------------------
class Word:
    """One shell word: `value` as the shell reads it; `live`, the text of its unquoted and double-quoted parts (where
    the shell still expands) and `bare`, of its unquoted parts only, each with `\\x1f` for what the quotes hid;
    `plain`: no quote or backslash at all; `esc`: a backslash or an ANSI-C quote was used."""
    __slots__ = ("value", "live", "bare", "plain", "esc", "start", "end")

    def __init__(self, value: str, live: str, bare: str, plain: bool, esc: bool, start: int, end: int = -1) -> None:
        self.value, self.live, self.bare, self.plain, self.esc, self.start, self.end = value, live, bare, plain, esc, start, end


class Op:
    """An operator: a separator (`;`, `&&`, `||`, `|`, a line end), a bracket, or a redirect with its `fd`."""
    __slots__ = ("op", "fd")

    def __init__(self, op: str, fd: str = "") -> None:
        self.op, self.fd = op, fd


_RUN = re.compile(r"""[^ \t\r\n'"\\;&|()<>\x60]+""")


_DQ_RUN = re.compile(r'[^"\\]+')


_ANSI_BODY = re.compile(r"(?:[^'\\]|\\.)*", re.S)


_ANSI_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|(.))", re.S)


HID = "\x1f"


def _ansi(body: str) -> str:
    def char(m: re.Match) -> str:
        for k, base in ((1, 16), (2, 16), (3, 16), (4, 8)):
            if m.group(k):
                code = int(m.group(k), base)
                return chr(code) if 0 < code < 0x110000 else " "
        return {"n": "\n", "t": "\t", "r": "\r", "e": " ", "E": " ", "a": " ", "b": " ", "f": " ", "v": " "}.get(m.group(5), m.group(5))
    return _ANSI_ESCAPE.sub(char, body)


_EXTGLOB_SIGNS = "+@?!*"


def _extglob_start(last: str, loose: bool) -> bool:
    """Whether a `(` glued to a word that ends in `last` opens an extended glob group (`?(x)`, `*(x)`, `+(x)`, `@(x)`,
    `!(x)`). Always read so: bash needs `shopt -s extglob` on an earlier line, a state this reading cannot see, so a
    glued group is a glob either way (fail closed). `loose` (a `shopt` stands in the call): any parenthesis glued to a
    word, except a command substitution's `$(`."""
    end = last[-1:]
    return end in _EXTGLOB_SIGNS or (loose and end != "$")


def _group_end(text: str, i: int) -> int:
    """Where the extended glob group whose `(` stands at `text[i - 1]` ends: past its closing `)`, reading `'...'`,
    `"..."` and `\\x` as the shell does (a parenthesis inside a quote or after a backslash closes nothing)."""
    depth, j, n = 1, i, len(text)
    while j < n and depth:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c in "'\"":
            k = j + 1
            while k < n and text[k] != c:
                k += 2 if (c == '"' and text[k] == "\\") else 1
            j = k + 1
            continue
        depth += (c == "(") - (c == ")")
        j += 1
    return min(j, n)


def _tick_end(text: str, i: int) -> int:
    """Where the backquote pair whose opener stands before `text[i]` closes (-1: it does not), a backslash hiding the next character."""
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
        elif text[i] == _TICK:
            return i
        else:
            i += 1
    return -1


def lex(text: str, groups: bool = True) -> tuple[list, bool]:
    """(the words and operators of a shell text, whether a backslash stood outside a word). Lenient: a quote left open
    ends with the text, and a `#` starts no comment (what follows it is read as words: the careful direction). With
    `groups` a glued extended glob group is one `*` of the word; without, its parentheses are operators (see `readings`)."""
    loose = "shopt" in text
    toks: list = []
    val: list[str] = []
    live: list[str] = []
    bare: list[str] = []
    state = {"in": False, "plain": True, "esc": False, "start": 0, "stray": False, "tick": False}

    def end() -> None:
        if state["in"]:
            toks.append(Word("".join(val), "".join(live), "".join(bare), state["plain"], state["esc"], state["start"], i))
            val.clear()
            live.clear()
            bare.clear()
            state.update({"in": False, "plain": True, "esc": False})

    def begin(i: int) -> None:
        if not state["in"]:
            state["in"], state["start"] = True, i

    i, n = 0, len(text)
    while i < n:
        m = _RUN.match(text, i)
        if m:
            begin(i)
            s = m.group()
            val.append(s)
            live.append(s)
            bare.append(s)
            i = m.end()
            continue
        c = text[i]
        if c in " \t\r":
            end()
            i += 1
        elif c == "\n":
            end()
            toks.append(Op("\n"))
            i += 1
        elif c == "'":
            ansi = state["in"] and bool(bare) and bare[-1].endswith("$")
            begin(i)
            state["plain"] = False
            if ansi:                                         # $'...': the shell decodes its escapes
                for part in (val, live, bare):
                    part[-1] = part[-1][:-1]
                body = _ANSI_BODY.match(text, i + 1)
                val.append(_ansi(body.group()))
                state["esc"] = True
                i = body.end() + 1
            else:
                j = text.find("'", i + 1)
                j = n if j < 0 else j
                val.append(text[i + 1:j])
                i = j + 1
            live.append(HID)
            bare.append(HID)
        elif c == '"':
            begin(i)
            state["plain"] = False
            bare.append(HID)
            i += 1
            while i < n and text[i] != '"':
                run = _DQ_RUN.match(text, i)
                if run:
                    val.append(run.group())
                    live.append(run.group())
                    i = run.end()
                    continue
                state["esc"] = True                          # a backslash inside double quotes
                nxt = text[i + 1:i + 2]
                if nxt != "\n":
                    val.append(nxt if nxt in ('"', "\\", "$", _TICK) else "\\" + nxt)
                live.append(HID)
                i += 2
            i += 1
        elif c == "\\":
            nxt = text[i + 1:i + 2]
            if nxt and nxt != "\n":
                begin(i)
                val.append(nxt)
                live.append(HID)
                bare.append(HID)
                state["plain"], state["esc"] = False, True
            else:
                state["stray"] = True                        # a line joined to the next, or a backslash at the end
            i += 2
        elif c in ";&|":
            end()
            two = text[i:i + 2]
            if two in ("&&", "||", ";;", "|&", "&>"):
                if two == "&>" and text[i + 2:i + 3] == ">":
                    two = "&>>"
                toks.append(Op(two))
                i += len(two)
            else:
                toks.append(Op(c))
                i += 1
        elif c == _TICK:
            if state["tick"]:                                # the pair's closing backquote: as the `)` of a `$(`
                end()
                toks.append(Op(")"))
                state["tick"] = False
                i += 1
            elif _tick_end(text, i + 1) < 0:                 # no closing one: the backquote is a letter of the word (the careful reading)
                begin(i)
                for part in (val, live, bare):
                    part.append(_TICK)
                state["plain"] = False
                i += 1
            else:                                            # a pair: one reading with the dollar-paren form: a dollar word, a glued open paren, the body, a close paren
                begin(i)
                for part in (val, live, bare):
                    part.append("$")
                i += 1                                       # the dollar word spans the backquote it stands for
                end()
                toks.append(Op("(", "t"))
                state["tick"] = True
        elif groups and c == "(" and state["in"] and bare and _extglob_start(bare[-1], loose):
            j = _group_end(text, i + 1)                      # `+(a|b)`: the group is one glob sign, as the bracket class is
            sign = bare[-1][-1:] in _EXTGLOB_SIGNS
            for part in (val, live, bare):
                if sign:                                     # the group's own sign is part of it (`+(x)` is `*`, not `+*`)
                    part[-1] = part[-1][:-1]
                part.append("*")
            state["plain"] = False
            i = j
        elif c in "()":
            glued = state["in"]                              # `print(` or `$(`: the parenthesis is glued to the word before it
            end()
            toks.append(Op(c, "g" if glued else ""))
            i += 1
        else:                                                # < or >, with the digits glued before it as its fd
            fd = ""
            if state["in"] and state["plain"] and len(val) == 1 and val[0].isdigit():
                fd = val[0]
                val.clear()
                live.clear()
                bare.clear()
                state["in"] = False
            else:
                end()
            j = i + 1
            while j < n and j < i + 3 and text[j] in "<>&|":
                j += 1
            toks.append(Op(text[i:j], fd))
            i = j
    end()
    return toks, bool(state["stray"])


def readings(text: str) -> list[tuple[list, bool]]:
    """Every reading of a text's words that a shell with and without `extglob` could make of it: the glued glob groups as
    one `*` word each, and (when the text has a `(` at all) their parentheses as operators. A verdict that must hold for
    both is the union of what each names, or the first that is not a reader (a quoted parenthesis hides nothing)."""
    first = lex(text)
    if "(" not in text:
        return [first]
    return [first, lex(text, False)]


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


#: What `command_statements` holds at most: a text of many thousands of commands is read to this many.
MAX_COMMANDS = 2048


_SUBST = re.compile(r"\$\(|\x60")


def _bodies(live: str) -> list[str]:
    """The texts a word's expanding parts run: each command substitution (to its matching parenthesis) and each backquote pair."""
    out: list[str] = []
    n = len(live)
    for m in _SUBST.finditer(live):
        if len(out) >= 64:
            break
        if m.group() == _TICK:
            end = live.find(_TICK, m.end())
            if end > 0:
                out.append(live[m.end():end])
            continue
        depth, j = 1, m.end()
        while j < n and depth:
            depth += (live[j] == "(") - (live[j] == ")")
            j += 1
        out.append(live[m.end():j - 1 if depth == 0 else j])
    return out


class _Raw(str):
    """A word of a statement that is written out as the shell would read it (its expanding parts bare), not quoted."""


_UNSAFE_RAW = re.compile(r"""([\s'"\\;&|()<>#])""")


def _raw_word(tok: Word, value: str) -> _Raw:
    """An opaque word as the statement carries it: its expanding parts bare, except a word that is one double-quoted piece
    (`"$x"`), which keeps its quotes so a reader can tell that it is one word."""
    if tok.bare == HID and tok.live != HID and '"' not in value and "\\" not in value:
        return _Raw('"' + value + '"')
    return _Raw(_UNSAFE_RAW.sub(r"\\\1", value))


#: Commands that only show or search: the words after a substitution in their arguments are more arguments, never a command.
_SHOWS = frozenset({"echo", "printf", "ls", "cat", "grep", "rg", "wc", "head", "tail", "sort", "diff", "basename", "dirname"})


def _commands(text: str, toks: list, out: list[str], depth: int) -> None:
    cur: list[str] = []
    state = {"start": True, "skip": False, "array": False, "coproc": False}
    last = ""                                                # the last word read (what a glued parenthesis follows)
    outer: list[list[str]] = []                              # the commands that a backquote pair is inside of
    held: list[list[str] | None] = []                        # per open parenthesis: the command around a substitution that shows or searches

    def flush() -> None:
        if cur:
            out.append(" ".join(w if isinstance(w, _Raw) else shlex.quote(w) for w in cur))
            tail = state.pop("tail", None)
            if tail is not None and len(cur) - tail >= 2:    # two words or more after the substitution may still be a command of their own
                out.append(" ".join(w if isinstance(w, _Raw) else shlex.quote(w) for w in cur[tail:]))
            cur.clear()
        state.pop("tail", None)
        state["start"] = True

    for tok in toks:
        if len(out) > MAX_COMMANDS:
            return
        if isinstance(tok, Op):
            if tok.op == "(" and tok.fd and last.endswith("="):
                cur.clear()                                  # `x=(a b)`: an array's words are no command
                state["array"] = True
                held.append(None)
            elif tok.op == "(" and tok.fd and last not in KEEPS_START and not last.endswith(("$", "<", ">")):
                last = ""                                    # `print(`, `f(`: a call's or a definition's parenthesis, no command starts
                held.append(None)
            elif tok.op in SEPARATORS:
                state["array"] = False
                state["skip"] = False                        # `cat <(hermes x)`: the group after a redirect holds commands
                if tok.op == "(":                            # a backquote pair inside a command that only shows or searches (as before rel-fix3): its words go on after it
                    held.append(cur[:] if tok.fd == "t" and cur[:1] and cur[0] in _SHOWS else None)
                flush()
                if tok.op == ")" and held:
                    again = held.pop()
                    if again is not None:
                        cur[:] = again                       # a lone word after the pair (echo, then the word hermes) is an argument of echo, no command starts
                        state["start"] = False
                        state["tail"] = len(again)
            else:
                state["skip"] = True                         # a redirect's target is no argument
            continue
        if depth < MAX_DEPTH and ("$(" in tok.live or _TICK in tok.live):
            for body in _bodies(tok.live):
                out.extend(command_statements(body, depth + 1))
        if state["skip"] or state["array"]:
            state["skip"] = False
            continue
        value = tok.value
        last = value
        if state["start"] and value in KEEPS_START:
            state["coproc"] = value == "coproc"
            continue
        if value == "{" and (cur[0] == "function" if len(cur) == 2 else len(cur) == 1 and state["coproc"]):
            cur.clear()                                      # `function NAME {` and `coproc NAME {`: the body's commands start here
            state["start"], state["coproc"] = True, False
            continue
        opens = tok.plain and value.startswith(_TICK) and value.count(_TICK) == 1
        closes = tok.plain and value.endswith(_TICK) and value.count(_TICK) == 1
        if opens:                                            # `echo \x60hermes ...\x60`: a command starts inside the word
            outer.append(cur[:])                             # the command around it goes on after the closing one
            cur.clear()
            state["start"] = True
            value = value[1:]
        if closes:
            value = value[:-1]
        if value:
            # an opaque word keeps its expanding parts bare in the statement, so the reader of a Hermes call sees it as one
            cur.append(_raw_word(tok, value)
                       if not (opens or closes) and 0 <= tok.start < tok.end and is_opaque(text[tok.start:tok.end]) else value)
            state["start"] = False
        if closes and outer:
            flush()
            cur[:] = outer.pop()
            state["start"] = False
    flush()
    while outer:                                             # a backquote left open
        cur[:] = outer.pop()
        flush()


def command_statements(text: str, depth: int = 0) -> list[str]:
    """Every command of a shell text, one text each, wherever the shell starts one: after a separator or a line end, a
    parenthesis or brace, a negation, a control word (then, else, do, if, while, time), a case arm, and inside a command
    substitution or a backquote pair (also inside double quotes). The words are as the shell reads them, re-quoted, so the
    text splits to the same words."""
    return list(_command_statements(text, depth)) if isinstance(text, str) else []


@functools.lru_cache(maxsize=16)
def _command_statements(text: str, depth: int) -> tuple[str, ...]:
    """`command_statements` of one text, read once however many rules ask for the same text."""
    out: list[str] = []
    for reading in line_readings(text):
        for toks, _ in readings(reading[:MAX_TEXT]):
            _commands(reading, toks, out, depth)
    return tuple(out)


SEPARATORS = frozenset({";", "&&", "||", "|", "|&", "&", "\n", "(", ")", ";;"})


#: Words after which a statement's command word still follows: the shell's control words and an assignment.
KEEPS_START = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "{", "time", "coproc"})



# -- statements as text, the lead of a command ---------------------------------------------------------------------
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


_LEAD_WORD = "word"                                           # the place where the next word of the lead starts


#: what was just read -> (what may come next, what it leaves). Each pattern takes whole words: one way to match.
_LEAD_STEPS = {name: [(re.compile(src), then) for src, then in steps] for name, steps in {
    _LEAD_WORD: [
        (r"""(?:[({!]|\$\(|\w+=\$\()\s*+""", _LEAD_WORD),
        (r"""(?:if|then|else|elif|do|while|until|time|exec|nohup|command|env\b|uv\s+run|python[\d.]*+(?:\s+-m(?=\s))?+)\s++""", _LEAD_WORD),
        (ASSIGNED + r"""\s++""", _LEAD_WORD),
        (r"""(?:sudo)(?=\s)""", "as user"), (r"""hermes(?=\s)""", "hermes"), (r"""timeout(?=\s)""", "timeout"),
        (r"""nice(?=\s)""", "nice"), (r"""watch(?=\s)""", "watch"),
    ],
    # `sudo`, or an option's argument: the next word of the lead, or an option
    "as user": [(r"""\s++""", _LEAD_WORD), (r"""\s+-\w++(?=\s)""", "as-user option")],
    # a `sudo` option: the same, or its argument
    "as-user option": [(r"""\s++""", _LEAD_WORD), (r"""\s+-\w++(?=\s)""", "as-user option"), (r"""\s+""" + _ARG, "as user")],
    "hermes": [(r"""\s++""", _LEAD_WORD), (r"""\s+(?:-p|--profile)(?:=|\s+)""" + _ARG, "hermes")],
    # `timeout`: options (`-k` and `-s` with or without an argument), then its duration, which it must have
    "timeout": [(r"""\s+-[ks]\s+[\w.+]++(?=\s)""", "timeout"), (r"""\s+--?[\w-]++(?:=[\w.+]++)?+(?=\s)""", "timeout"),
                (r"""\s+[\d.]++[smhd]?+\s++""", _LEAD_WORD)],
    "nice": [(r"""\s++""", _LEAD_WORD), (r"""\s+(?:-n\s*+-?\d++|--adjustment=-?\d++|-\d++)\s++""", _LEAD_WORD)],
    "watch": [(r"""\s++""", _LEAD_WORD), (r"""\s+-n\s*+[\d.]++(?=\s)""", "watch"), (r"""\s+--interval=[\d.]++(?=\s)""", "watch"),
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
        todo, seen = [(_LEAD_START.match(text, pos, end).end(), _LEAD_WORD)], set()
        while todo:
            at = todo.pop()
            if at in seen:
                continue
            seen.add(at)
            place, read = at
            if read is _LEAD_WORD and place >= last and self._tail.fullmatch(text, place, end):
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



# -- words of a statement ------------------------------------------------------------------------------------------
_LONG_WORD = 4096


def split_words(text: str) -> list[str]:
    """`shlex.split` of a text, but never of one with a word longer than `_LONG_WORD` (shlex joins a word one character at a
    time: a single 100 KB word, as a chain of home variables fills to, took seconds and grew with the square; a word that
    long is no command or option). Raises ValueError, as shlex does for an open quote."""
    if len(text) > _LONG_WORD and max(map(len, text.split()), default=0) > _LONG_WORD:
        raise ValueError("a word too long to split")
    return list(_split_cached(text))      # one text is read by several rules, each of its calls the same split


@functools.lru_cache(maxsize=64)
def _split_cached(text: str) -> tuple[str, ...]:
    return tuple(shlex.split(text, comments=False, posix=True))


def words(statement: str) -> list[str]:
    try:
        return split_words(statement)
    except ValueError:
        return statement.replace('"', " ").replace("'", " ").split()


def posix_split(text: str) -> list[str]:
    """`shlex.split` of a text, exactly (a ValueError for an open quote): for a rule that wants the words of a command
    line as a POSIX shell reads them, with none of the fallbacks of `words`."""
    return shlex.split(text)


def quote(word: str) -> str:
    """A word quoted so that `words` reads it back as the one word."""
    return shlex.quote(word)


def unquoted(text: str) -> str:
    """`text` with each line's words as the shell reads them: every quote and backslash undone (`~/.he"rm"es`,
    `ke''ys`, `\\keys`, `.e''nv`). A line the shell could not split (an open quote) stays as written."""
    if not any(c in text for c in "'\"\\"):
        return text
    out = []
    for line in text.split("\n"):
        try:
            out.append(" ".join(split_words(line)))
        except ValueError:
            out.append(line)
    return "\n".join(out)



# -- the spellings of a text ---------------------------------------------------------------------------------------
# The quotes a shell drops: empty pairs and backslashes inside a word (`acc''ess`, `main\\net`), and a quote pair around a
# single word (`'agent'`). Quoted text with spaces (display text, a message) keeps its quotes, so it is not read as a command.
_INSIDE_WORD = re.compile(r"""(?<=\w)(?:''|""|\\)(?=\w)""")


_ONE_WORD = re.compile(r"""(['"])([\w./-]+)\1""")


# ANSI-C quotes: `$'...'` is a quoted word whose escapes the shell decodes (`$'\x62ackup'` is `backup`); `$"..."` is a
# plain double-quoted word.
_ANSI_C = re.compile(r"""\$'((?:[^'\\\n]|\\.)*)'""")


_SPELL_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|c.|(.))", re.S)


_PLAIN_WORD = re.compile(r"[\w./-]*")


# A brace list in a word: `b{ackup,ob}`, `{b,x}ackup`, `emp{oria,}`, `b{ac{kup,x},y}`. The shell writes each word
# out; a list with a space in it is not a list to the shell. Only a short word is written out (a command word is
# short; minified JSON is one long word), and at most 64 words of it.
_BRACE_WORD = re.compile(r"(?:(?<=\s)|^)[^\s{}]{0,80}\{[^\s]{1,200}?\}[^\s{}]{0,80}(?=\s|$)")


_BRACE_LIST = re.compile(r"\{([^{}]*,[^{}]*)\}")


def ansi_c(m: re.Match) -> str:
    """The word an ANSI-C quoted string is, its escapes decoded; kept in quotes when it is more than one plain word."""
    def char(e: re.Match) -> str:
        code = next((int(g, 8 if i == 3 else 16) for i, g in enumerate(e.groups()[:4]) if g), None)
        if code is not None:
            return chr(code) if 0 < code < 0x110000 else " "
        named = e.group(5) or ""
        return " " if named in "ntrabeEfv" else named
    word = _SPELL_ESCAPE.sub(char, m.group(1))
    return word if _PLAIN_WORD.fullmatch(word) else "'" + word.replace("'", " ") + "'"


def brace_lists(text: str) -> str:
    """`text` with each word that holds a brace list written out as the words the shell makes of it."""
    def words(m: re.Match) -> str:
        done, todo = [], [m.group()]
        while todo and len(done) + len(todo) <= 64:
            word = todo.pop()
            inner = _BRACE_LIST.search(word)            # no brace inside it: the innermost list first
            if inner is None:
                done.append(word)
            else:
                todo += [word[:inner.start()] + item + word[inner.end():] for item in inner.group(1).split(",")]
        return " ".join(done + todo)
    return _BRACE_WORD.sub(words, text)


def spellings(texts):
    """Each text as written and as the shell reads it: quotes and backslashes removed (`acc''ess` and `main\net` are
    the words the shell reads; a word bag over the raw text is split by them), a backslash-newline joined, ANSI-C
    quotes decoded (`b$'a'ckup`), and, where Emporia may be named, a glued brace list written out (`b{ackup,ob}`)."""
    for text in texts:
        yield text
        plain = text.replace("\\\r\n", "").replace("\\\n", "")
        if "$" in plain:
            plain = _ANSI_C.sub(ansi_c, plain).replace('$"', '"')
        plain = _ONE_WORD.sub(r"\2", _INSIDE_WORD.sub("", plain))
        if plain != text:
            yield plain
        if "{" in plain and "emp" in plain.lower():
            written = brace_lists(plain)
            if written != plain:
                yield written


#: Paths may hold a brace list anywhere (`~/.hermes/{k,}eys`): written out where a path to the keys or a home's
#: secrets could be in it.
_PATH_BRACES = re.compile(r"\.h|key|\.e|auth", re.I)


def path_spellings(texts) -> list[str]:
    """Each text as written, as `spellings` reads it (and with a brace list written out where a path may hold one),
    and with every quote and backslash undone (`key_guard_hermes.unquoted`: `~/.he"rm"es/\\keys`): what a path to the
    keys, a secrets file or a home is matched in."""
    seen: list[str] = []
    for text in spellings(texts):
        for t in (text, unquoted(text)):
            for each in (t, brace_lists(t) if "{" in t and _PATH_BRACES.search(t) else t):
                if each not in seen:
                    seen.append(each)
    return seen



# -- the tree ----------------------------------------------------------------------------------------------------------
# What the rules read: a text as statements of words, each word as parts that say where its text comes from. The
# lexer above stays the scanner; the tree is built on its tokens, so a rule that reads the tree reads what the
# lexer's flat stream gave (the proof is the corpus, `tests/test_guard_corpus.py`).
#
# Provenance is the point: a rule asks "is this path word literal, or does a variable hide its start" by looking at
# a word's parts, never by a second pattern over its text. A part nobody can know has `value` None.
LIT, SQ, DQ, ANSI, ESC, TILDE, GLOB, EXTGLOB, BRACE, VAR, PARAM, BACKTICK = (
    "LIT", "SQ", "DQ", "ANSI", "ESC", "TILDE", "GLOB", "EXTGLOB", "BRACE", "VAR", "PARAM", "BACKTICK")
#: The parts whose text is what the shell reads (no expansion, no glob, no brace list, no home).
KNOWN = frozenset({LIT, SQ, DQ, ANSI, ESC})


class Part:
    """One piece of a word: `kind`, its source `text`, and `value` (what it becomes, None when nobody can know). `open`:
    a quote that the text ended inside."""
    __slots__ = ("kind", "text", "value", "open")

    def __init__(self, kind: str, text: str, value: str | None, open: bool = False) -> None:
        self.kind, self.text, self.value, self.open = kind, text, value, open


_LIT_RUN = re.compile(r"[^'\"\\$*?\[{~+@!(" + _TICK + r"]+")
_VAR_PART = re.compile(r"\$(?:\{[^}]*\}?|[A-Za-z_]\w*|[0-9@*#?$!-])?")
_CLASS_PART = re.compile(r"\[[!^]?\]?[^\]]*\]?")
_BRACE_PART = re.compile(r"\{[^{}]*\}")


def _dq_value(body: str) -> str | None:
    """What a double-quoted body reads as when nothing in it expands, else None."""
    if "$" in body or _TICK in body:
        return None
    out: list[str] = []
    i, n = 0, len(body)
    while i < n:
        if body[i] == "\\" and i + 1 < n:
            nxt = body[i + 1]
            if nxt != "\n":
                out.append(nxt if nxt in ('"', "\\", "$", _TICK) else "\\" + nxt)
            i += 2
        else:
            out.append(body[i])
            i += 1
    return "".join(out)


def word_parts(src: str, loose: bool = False) -> list[Part]:
    """The parts of one word's source text, in order; their texts add up to `src`. Linear: each character is read once.
    `loose`: a `shopt` stands in the text, so any parenthesis glued to the word opens an extended glob group."""
    parts: list[Part] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "'":
            if parts and parts[-1].kind == VAR and parts[-1].text == "$":          # `$'...'`: the shell decodes it
                parts.pop()
                m = _ANSI_BODY.match(src, i + 1)
                end = min(n, m.end() + 1)
                parts.append(Part(ANSI, "$" + src[i:end], _ansi(m.group()), open=m.end() >= n))
                i = end
                continue
            j = src.find("'", i + 1)
            end = n if j < 0 else j + 1
            parts.append(Part(SQ, src[i:end], src[i + 1:j if j >= 0 else n], open=j < 0))
            i = end
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            closed = j < n
            end = min(j + 1, n)
            parts.append(Part(DQ, src[i:end], _dq_value(src[i + 1:j if closed else n]), open=not closed))
            i = end
        elif c == "\\":
            parts.append(Part(ESC, src[i:i + 2], "" if src[i + 1:i + 2] == "\n" else src[i + 1:i + 2]))   # a backslash-newline joins lines
            i += 2
        elif c == "$":
            m = _VAR_PART.match(src, i)
            text = m.group()
            parts.append(Part(PARAM if text.startswith("${") else VAR, text, None))
            i = m.end()
        elif c == _TICK:
            j = src.find(_TICK, i + 1)
            end = n if j < 0 else j + 1
            parts.append(Part(BACKTICK, src[i:end], None, open=j < 0))
            i = end
        elif c in "*?+@!" and src[i + 1:i + 2] == "(":
            end = _group_end(src, i + 2)
            parts.append(Part(EXTGLOB, src[i:end], None))
            i = end
        elif c == "(" and loose and i and src[i - 1] != "$":
            end = _group_end(src, i + 1)
            parts.append(Part(EXTGLOB, src[i:end], None))
            i = end
        elif c in "*?":
            parts.append(Part(GLOB, c, None))
            i += 1
        elif c == "[":
            m = _CLASS_PART.match(src, i)
            parts.append(Part(GLOB, m.group(), None))
            i = m.end()
        elif c == "{" and (m := _BRACE_PART.match(src, i)):
            parts.append(Part(BRACE, m.group(), None))
            i = m.end()
        elif c == "~" and i == 0:
            j = src.find("/", 1)
            end = n if j < 0 else j
            parts.append(Part(TILDE, src[:end], None))
            i = end
        else:
            m = _LIT_RUN.match(src, i)
            text = m.group() if m else c
            parts.append(Part(LIT, text, text))
            i += len(text)
    return parts


def is_opaque(src: str) -> bool:
    """Whether a word's source text is no plain literal: what the shell makes of it is not what it spells. Read from the
    word's parts (`word_parts`): an expansion, a substitution or a backquote pair (also inside double quotes), a glob sign
    (`*`, `?`, a `[...]` class), an extended glob group, or an unquoted brace group with a comma or `..` in it. A quoted
    character is a literal one."""
    unquoted = []
    for p in word_parts(src):
        k = p.kind
        if k in (VAR, PARAM, BACKTICK, EXTGLOB) or (k == DQ and p.value is None):
            return True
        if k == GLOB:
            if p.text[:1] != "[" or "]" in p.text or any(c in p.text for c in "$*?" + _TICK):
                return True
        elif k in (LIT, BRACE, TILDE):
            unquoted.append(p.text)
    text = "".join(unquoted)
    i = text.find("{")
    return i >= 0 and ("," in text[i:] or ".." in text[i:])


_GAP = re.compile(r"\s+|\S+")


def opaque_words(text: str, spans: list | None = None) -> list[bool]:
    """`_opaque_words` (below) of a text, read once for every statement that is the same text again (a text that repeats a command
    thousands of times asks the same question of each copy)."""
    flags, where = _opaque_words(text)
    if spans is not None:
        spans.extend(where)
    return list(flags)


@functools.lru_cache(maxsize=512)
def _opaque_words(text: str) -> tuple[tuple[bool, ...], tuple[tuple[int, int], ...]]:
    """One flag per word of `text`, whether it is no plain literal (`is_opaque`). Words are cut at blanks outside quotes, as
    `shlex.split` cuts them (an operator sign glued to a word belongs to it; one on its own is a word with no flag), so the
    list lines up with `words` when that read the same text. Also each word's (start, end) in `text`."""
    toks, _ = lex(text)
    out: list[bool] = []
    spans: list[tuple[int, int]] = []
    state = {"open": False, "flag": False, "start": -1}

    def close(at: int) -> None:
        if state["open"]:
            word = text[state["start"]:at]                   # the whole word as the blanks cut it (a `(` glued into it splits its tokens)
            out.append(state["flag"] or is_opaque(word))
            spans.append((state["start"], at))
            state["open"] = state["flag"] = False

    def opens(at: int) -> None:
        if not state["open"]:
            state["open"], state["start"] = True, at

    def gap(piece: str, base: int) -> None:
        for m in _GAP.finditer(piece):
            if m.group()[0].isspace():
                close(base + m.start())
            else:
                opens(base + m.start())

    pos = 0
    for t in toks:
        if not isinstance(t, Word):
            continue
        gap(text[pos:t.start], pos)
        opens(t.start)
        state["flag"] = state["flag"] or is_opaque(text[t.start:t.end])
        pos = t.end
    gap(text[pos:], pos)
    close(len(text))
    return tuple(out), tuple(spans)


_ASSIGN_WORD = re.compile(r"[A-Za-z_]\w*\+?=")


def prefix_assignments(text: str, depth: int = 0, base: int = 0, out: set[int] | None = None) -> set[int]:
    """The start offsets (in `text`) of each assignment word that has another word after it in its command: `x=1 cmd`,
    `x=1 y=2`. Such an assignment is a prefix of that command (the shell expands the command's words before it takes
    effect), where a bare `x=1` or `export x=1` sets a variable for what follows. A word that is one quoted text
    (`sh -c 'x=1 cmd'`) is read the same way, `MAX_DEPTH` deep."""
    out = set() if out is None else out
    for stmt in parse(text).statements:
        words = stmt.words
        srcs = [text[w.start:w.end] if w.start >= 0 else "" for w in words]
        assign = [bool(_ASSIGN_WORD.match(src)) for src in srcs]
        prefix = [False] * len(words)
        for i in range(len(words) - 2, -1, -1):          # right to left: an assignment is a prefix when a word that is no assignment
            if assign[i]:                                # follows it, or when the assignment next to it is one (the last of a chain decides)
                prefix[i] = prefix[i + 1] if assign[i + 1] else True
        for i, w in enumerate(words):
            if w.start < 0:
                continue
            src = srcs[i]
            if assign[i] and prefix[i]:
                out.add(base + w.start)
            elif depth < MAX_DEPTH and len(src) > 2 and src[0] in "'\"" and src[-1] == src[0] and any(c in src for c in " ;\n"):
                prefix_assignments(src[1:-1], depth + 1, base + w.start + 1, out)
    return out


class Redirect:
    """A redirect: `op`, the digits glued before it (`fd`), its `target` word (None when no word follows), and for a
    here-document the text of its `body` (and whether the shell still expands it: an unquoted tag). The words of the
    body stay among the statements' words, as the lexer reads them (the careful reading)."""
    __slots__ = ("op", "fd", "target", "body", "body_live")

    def __init__(self, op: str, fd: str, target: Word | None) -> None:
        self.op, self.fd, self.target, self.body, self.body_live = op, fd, target, None, False


class Statement:
    """The words of one command, in source order (`sequence` holds the redirects among them), and `end`: the operator
    that ends it (`;`, `&&`, `||`, `|`, `|&`, `&`, a line end, a bracket) or "" at the end of the text. A redirect's
    target is its own, and is not among `words`."""
    __slots__ = ("sequence", "end")

    def __init__(self) -> None:
        self.sequence: list = []
        self.end = ""

    @property
    def words(self) -> list:
        return [x for x in self.sequence if isinstance(x, Word)]

    @property
    def redirects(self) -> list:
        return [x for x in self.sequence if isinstance(x, Redirect)]

    def each_word(self):
        """Every word in source order, a redirect's target in its place."""
        for x in self.sequence:
            if isinstance(x, Word):
                yield x
            elif x.target is not None:
                yield x.target


class Script:
    """A text as the lexer reads it: `tokens` (the flat stream), `statements`, `stray` (a backslash outside a word) and
    `opaque`: a construct this reader does not model, which a rule reads as the worst case (a command substitution, a
    backquote pair, a here-document, a quote left open, a text past `MAX_TEXT`)."""
    __slots__ = ("text", "tokens", "statements", "stray", "opaque")

    def __init__(self, text: str, tokens: list, stray: bool) -> None:
        self.text, self.tokens, self.stray, self.statements, self.opaque = text, tokens, stray, [], False

    def words(self):
        return (t for t in self.tokens if isinstance(t, Word))


def _here_body(text: str, tag: Word, strip_tabs: bool, unended: set | None = None) -> str:
    """The lines after the line that holds a here-document's tag, up to the line that is the tag alone. `unended`: the
    (tag, strip) pairs already read to the end of the text with no closing line: a later one has none either, so its body
    is the rest of the text (a text of thousands of `<<X` lines read each line once, not once for every tag)."""
    nl = text.find("\n", tag.end)
    if nl < 0:
        return ""
    key = (tag.value, strip_tabs)
    if unended is not None and key in unended:
        return text[nl + 1:]
    out, pos, closed = [], nl + 1, False
    while pos <= len(text):
        e = text.find("\n", pos)
        line = text[pos:] if e < 0 else text[pos:e]
        if (line.lstrip("\t") if strip_tabs else line) == tag.value:
            closed = True
            break
        out.append(line)
        if e < 0:
            break
        pos = e + 1
    if not closed and unended is not None:
        unended.add(key)
    return "\n".join(out)


def build(text: str, toks: list, stray: bool) -> Script:
    """The tree of a lexer reading (`lex`, or one of `readings`)."""
    script = Script(text, toks, stray)
    opaque = stray or len(text) > MAX_TEXT
    loose = "shopt" in text
    cur = Statement()
    i, n = 0, len(toks)
    unended: set = set()
    while i < n:
        tok = toks[i]
        i += 1
        if isinstance(tok, Word):
            cur.sequence.append(tok)
            if not opaque and tok.end > tok.start >= 0 and (_TICK in tok.live or "'" in tok.live or '"' in tok.live
                                                            or "'" in text[tok.start:tok.end] or '"' in text[tok.start:tok.end]):
                opaque = any(p.kind == BACKTICK or p.open for p in word_parts(text[tok.start:tok.end], loose))
        elif tok.op in SEPARATORS:
            if tok.op == "(" and tok.fd:                         # a parenthesis glued to a word: a dollar-paren, a backquote pair's opener (fd t), `<(`, `print(`
                before = cur.sequence[-1] if cur.sequence else None
                opaque = opaque or tok.fd == "t" or not isinstance(before, Word) or text[:before.end].endswith("$")
            cur.end = tok.op
            script.statements.append(cur)
            cur = Statement()
        else:
            target = toks[i] if i < n and isinstance(toks[i], Word) else None
            if target is not None:
                i += 1
            red = Redirect(tok.op, tok.fd, target)
            if target is None and i < n and getattr(toks[i], "op", "") == "(":      # `<(cmd)`, `>(cmd)`: process substitution
                opaque = True
            if tok.op in ("<<", "<<-") and target is not None:
                red.body = _here_body(text, target, tok.op == "<<-", unended)
                red.body_live = target.plain
                opaque = True
            cur.sequence.append(red)
    if cur.sequence:
        script.statements.append(cur)
    script.opaque = opaque
    return script


def scripts(text: str) -> list[Script]:
    """Every reading of a text (`readings`) as a tree."""
    return [build(text, toks, stray) for toks, stray in readings(text)]


def parse(text: str) -> Script:
    """The tree of a text (its first reading: glued extended glob groups are one `*` word each)."""
    toks, stray = lex(text)
    return build(text, toks, stray)


# -- a statement whose arguments are data ------------------------------------------------------------------------------------
# Data-ness is POSITIVE and applies to a WHOLE TEXT, never to one statement beside others: a statement is data only in the shapes listed
# here, and only when EVERY statement of the text is itself a data statement or an inert reader (`_inert_scan`). Nothing else may stand
# anywhere in the text, whether or not it writes a file: not `hash`, `enable`, `export`, `alias`, `set`, `shopt`, `cd`, `source`,
# `eval`, `exec`, an assignment, `env`, a function. (Such a statement can change what a later word of the same text names: `hash -p
# /usr/bin/env grep` makes `grep` run its arguments.) The shapes: `echo`, `printf` (no option but `--`), a searcher (`grep`, `egrep`,
# `fgrep`, `rg`) without an option that runs a program, `git commit` with message-style options only, `gh pr|issue create|comment` with
# title/body options only, `hermes send`. The program is the statement's first word, spelled plainly, and the word after it is the
# sub-command (an option before it makes the statement no data). A call with a terminal (`pty`) is never data (a pager or an editor may
# start there). Every pipe leads into an inert reader, every output redirect goes to another descriptor, `/dev/null` or a plainly named
# document that nothing else in the text names (and a text that writes a document is asked about when it spells a person-only command:
# `key_guard._doc_command_ask`).
#: The one sub-command of `git` whose arguments are text for a person (a message), never a remote, a program or a path to run.
#: (`fetch`, `pull`, `push` and `remote` take a remote: `ext::COMMAND` runs the command. `log`, `show`, `diff`, `grep`, `branch`,
#: `tag`, `stash` start a pager on a terminal. `add`, `checkout`, `switch`, `merge`, `status`, `notes`, `blame` are given up with them:
#: a false question is acceptable, a false allow is not.)
_DATA_GIT = frozenset({"commit"})
#: `gh pr|issue` and the sub-commands of each that are a title and a body.
_DATA_GH = {"pr": frozenset({"create", "comment"}), "issue": frozenset({"create", "comment"})}
#: The options of a data `gh` statement (`--web`, `--editor`, `--body-file`, `--recover` are not here).
_GH_OPTION = frozenset({"-t", "--title", "-b", "--body", "-B", "--base", "-H", "--head", "-l", "--label", "-a", "--assignee",
                        "-m", "--milestone", "-R", "--repo", "-d", "--draft"})
#: Programs that only print or search their arguments. (`ag` and `ack` take `--pager COMMAND`: not among them.)
_DATA_PROGRAMS = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg"})
#: Options after which a searcher runs a program: its arguments are no longer data.
_RUNS_PROGRAM = ("--pre", "--exec", "--hostname-bin")
#: The options of a data `git` statement: each of these runs nothing. Any other option (`-c`, `-O`, `--receive-pack=`, `--upload-pack=`,
#: `--config-env=`, `--exec=`, `--output=`, `--ext-diff`, an editor) and the statement is read as a command.
_GIT_OPTION = re.compile(r"--|-[amqvsnpuAfdDbBiESGFrlwt0-9]+|--(?:message|amend|no-edit|no-verify|allow-empty|all|grep|oneline|stat|cached|"
                         r"staged|name-only|name-status|author|since|until|format|pretty|graph|decorate|force|force-with-lease|tags|"
                         r"set-upstream|signoff|quiet|verbose|short|porcelain|abbrev-commit|no-color|invert-grep|regexp-ignore-case|"
                         r"fixed-strings|all-match|max-count|reverse|date|patch|dry-run|annotate|cleanup|no-ff|ff-only|squash|rebase|"
                         r"prune|track|delete|list|show-current)(?:=.*)?", re.S)
#: A text that hands words onward: a pipe or a here-string into a shell or an interpreter, `eval`, `source`, `xargs`, `alias`, `sh -c`, a
#: command substitution (its words are run) or an `emporia`-named script written for later. Where this is present no statement is data.
#: Kept beside the positive shapes: what it names was never data, so the shapes can only take away from what it leaves.
_HANDS_ON = re.compile(r"[|&]\s*(?:su(?:do)\s+|env\s+)?(?:\S*/)?(?:ba|z|da|k|a)?sh\b|[|&]\s*(?:eval|source|xargs|python\d*|node|perl|ruby|php|"
                       r"awk|tee)\b|(?:^|[\s;({])(?:eval|source|xargs|alias)\s|\bsh\s+-c\b|<<<|\bbash\s+<\(|\$\(|" + _TICK, re.I)
#: The programs a data statement may be piped into: each only reads its input and prints, with no option that runs a program or writes a
#: file (so not `sort`: `--compress-program`, `-o`; not `uniq`: its second name is an output file; not `less`, `tee`, `sed`, `awk`,
#: `xargs`, a shell, `at`, a mailer or any name this list does not hold).
_INERT_READERS = frozenset({"cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "cut", "tr"})
#: A document a data statement may be redirected into: a plain path (no variable, glob, hidden folder or hidden name) whose name ends in
#: one of these. Nothing reads such a file as a script on its own: a shell start file (a hidden name in the home), a timer folder,
#: a hook, a unit, a `*.sh` all have another name, and a hidden one is refused whatever it ends in.
_DOCUMENT = re.compile(r"(?:~/|/)?(?:(?:\.\.?|[A-Za-z0-9_][\w-]*(?:\.[\w-]+)*)/)*[A-Za-z0-9_][\w-]*(?:\.[\w-]+)*\.(?:md|txt|log|json|jsonl|csv|out|diff|patch)")
#: A place a shell, a login or a timer reads commands from, whatever the file is called there (named so the rule is stated, not implied).
_START_PLACE = re.compile(r"(?i)(?:^|/)(?:\.[^/]*|etc|cron[^/]*|init\.d|profile\.d|rc\.d|systemd|autostart|hooks|bin|sbin)(?:/|$)")


#: Programs after which the next word is still the program (`env X=1 cmd`, `time cmd`, `command cmd`).
_PASS_THROUGH = frozenset({"env", "command", "builtin", "nohup", "time", "exec", "stdbuf", "nice", "ionice"})


def command_of(stmt: str) -> tuple[str, list[str]]:
    """(the program a statement runs, the words after it): a leading assignment or pass-through program is skipped, a path is its base
    name (`/usr/bin/git`). ("", []) for a statement with no program. (For a rule that names a program to refuse; a data statement is
    read stricter: its program is its first word.)"""
    ws = words(stmt)
    i = 0
    while i < len(ws) and (re.fullmatch(r"[A-Za-z_]\w*=.*", ws[i]) or ws[i].rsplit("/", 1)[-1].lower() in _PASS_THROUGH or ws[i].startswith("-")
                           and i > 0 and ws[i - 1].rsplit("/", 1)[-1].lower() in _PASS_THROUGH):
        i += 1
    return (ws[i].rsplit("/", 1)[-1].lower(), ws[i + 1:]) if i < len(ws) else ("", [])


def _data_words(ws: list[str]) -> bool:
    """Whether a statement with these words (its program first) is one of the data shapes: see above."""
    if not ws:
        return False
    prog, rest = ws[0], ws[1:]
    if prog == "echo":
        return True
    if prog == "printf":
        return not rest or not rest[0].startswith("-") or rest[0] == "--"      # `printf -v NAME` sets a variable: no option but `--`
    if prog in _DATA_PROGRAMS:
        return not any(w == o or w.startswith(o + "=") for w in rest for o in _RUNS_PROGRAM)
    if prog == "git":                                         # the sub-command is the word right after `git`: `git -c … commit` is no data
        return bool(rest) and rest[0] in _DATA_GIT and all(_GIT_OPTION.fullmatch(w) for w in rest[1:] if w.startswith("-"))
    if prog == "gh":
        return len(rest) > 1 and rest[1] in _DATA_GH.get(rest[0], ()) and all(
            w.split("=", 1)[0] in _GH_OPTION for w in rest[2:] if w.startswith("-"))
    return prog == "hermes" and bool(rest) and rest[0] == "send"   # `hermes -m send …` is `hermes emporia …` with a model named send


def _safe_redirect(red: Redirect, text: str) -> tuple[bool, bool]:
    """(whether a redirect is one a data text may hold, whether it writes a document)."""
    if red.op in ("<", "<&"):
        return True, False                                   # an input: what is read is the reader's matter (see `_inert_text`)
    if red.op.startswith("<<") or red.target is None:        # a here-document, a here-string, `>(cmd)`
        return False, False
    name = red.target.value
    if red.op == ">&" and (name.isdigit() or name == "-") or name == "/dev/null":
        return True, False
    if not red.target.plain or not _DOCUMENT.fullmatch(name) or _START_PLACE.search(name):
        return False, True
    return text.count(name.rsplit("/", 1)[-1]) == 1, True    # named once: nothing else in the text runs, sources or reads it


#: The programs a data statement starts with, and the most documents one data text writes (each is counted in the whole text).
_DATA_HEADS = _DATA_PROGRAMS | {"git", "gh", "hermes"}
_MAX_DOCUMENTS = 8
_DATA_STARTS = tuple([name] for name in sorted(_DATA_HEADS))

#: Set for the call being judged (`key_guard._decide`): a call with a terminal (`pty`) has no data statement, and `without_exemption` is
#: how the guard asks what a text would be read as with no exemption (a text that writes a document is asked about, not allowed).
_NO_EXEMPTION: contextvars.ContextVar[bool] = contextvars.ContextVar("emporia_no_data_exemption", default=False)


def with_pty(args) -> contextvars.Token:
    """Take the exemption away for the call these args describe when it runs on a terminal (`pty` set to anything but false, 0 or none);
    a nested judgement of the same call keeps it. Returns the token for `reset_pty`."""
    pty = args.get("pty") if isinstance(args, dict) else None
    on = pty not in (None, False, 0, "", "0", "false", "False", "no", "none", "null")
    return _NO_EXEMPTION.set(_NO_EXEMPTION.get() or on)


def reset_pty(token: contextvars.Token) -> None:
    _NO_EXEMPTION.reset(token)


@contextlib.contextmanager
def without_exemption():
    """Within this block no statement is a data statement."""
    token = _NO_EXEMPTION.set(True)
    try:
        yield
    finally:
        _NO_EXEMPTION.reset(token)


def _statement_is_data(st) -> bool:
    """One statement of a tree: its program is its first word, spelled plainly, every word plain or free of a substitution, and the
    words are one of the data shapes."""
    ws = st.words
    if not ws or not ws[0].plain or ws[0].value not in _DATA_HEADS:
        return False
    if not all(w.plain or "$" not in w.live and _TICK not in w.live for w in ws):
        return False
    return _data_words([w.value for w in ws])


@functools.lru_cache(maxsize=16)
def _inert_scan(text: str) -> tuple[bool, bool]:
    """(whether `text` is inert, whether it writes a document). Inert: nothing in it can take a data statement's words and run them, in
    every reading: no construct this reader does not model, no group or function, EVERY statement a data statement (`_statement_is_data`)
    or an inert reader after a pipe, every pipe into an inert reader, every output redirect a safe one (`_safe_redirect`)."""
    if _HANDS_ON.search(text):
        return False, False
    writes_any = False
    for script in scripts(text):
        if script.opaque or script.stray or not script.statements:
            return False, False
        piped, writes = False, 0
        for st in script.statements:
            ws = st.words
            first = ws[0] if ws else None
            name = first.value if first is not None and first.plain else ""
            if st.end in ("(", ")", ";;") or first is None or not name:
                return False, False
            if piped and name not in _INERT_READERS:
                return False, False
            if not (_statement_is_data(st) or piped and name in _INERT_READERS):
                return False, False
            for red in st.redirects:
                safe, document = _safe_redirect(red, text)
                if not safe:
                    return False, False
                writes += document
            piped = st.end in ("|", "|&")
        if piped or writes > _MAX_DOCUMENTS:
            return False, False
        writes_any = writes_any or bool(writes)
    return True, writes_any


def _inert_text(text: str) -> bool:
    return _inert_scan(text)[0]


def writes_document(text: str) -> bool:
    """Whether `text` is a data text that writes a document (`echo '…' > notes.md`): the one thing a data text does beyond printing."""
    inert, writes = _inert_scan(text)
    return inert and writes


def only_prints(text: str) -> bool:
    """Whether every statement of `text` is the shell's own `echo` or `printf` (a data statement, plainly spelled) with no pipe and no file
    redirect: nothing a variable, a link or a file exported by an earlier call can rebind to another program in the next call."""
    for script in scripts(text):
        if script.opaque or script.stray or not script.statements:
            return False
        for st in script.statements:
            first = st.words[0] if st.words else None
            if first is None or not first.plain or first.value not in ("echo", "printf") or st.redirects \
                    or st.end in ("|", "|&") or not _statement_is_data(st):
                return False
    return _inert_text(text)


def is_data_statement(stmt: str, text: str) -> bool:
    """Whether every word after the program of `stmt` is data: the program only prints, files or searches it (`echo`, `printf`, a `git
    commit -m`, a `gh pr create --body`, a `grep PATTERN`, `hermes send`), so a sentence in it that names a command is no command. True
    only in the positive shapes above: `stmt` is ONE statement to the tree reader too (a quote the splitter and the shell end at
    different places makes it several), its first word is the program, EVERY statement of `text` is data or an inert reader, and the
    call has no terminal. Anything else is read as before."""
    if _NO_EXEMPTION.get() or stmt.split(None, 1)[:1] not in _DATA_STARTS:   # the program is the first word, spelled plainly
        return False
    tree = parse(stmt.strip())
    if tree.opaque or tree.stray or len(tree.statements) != 1:
        return False
    return _statement_is_data(tree.statements[0]) and _inert_text(text)
