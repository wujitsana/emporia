"""The key guard's rule for a protected place: an allowlist grammar (review of int-217).

Three reviews in a row found shell spellings past a rule that worked out WHAT a command does: first a list of write
verbs, then a list of readers with their writing flags. What a shell command does cannot be worked out completely,
so this rule does not try. It asks two questions that can be answered:

* `names_protected`: does the call NAME a protected place (`guard_facts.PLACES`: the plugin's data folder, the
  profile's `config.yaml`, its `cron/jobs.json`, the keys folder), in any form? Conservative and textual: a path
  under a place, a glob, brace or variable word that could become one, a folder that holds one, a `cd` toward one,
  the place's name pieces in interpreter code. When in doubt, yes. No glob is walked on the disk.
* `simple_reader`: is the WHOLE call one of a few plain reading shapes? Strict: every statement starts with a
  command of `READERS`, with only the flags its row lists and plain words for arguments. Anything else is not.

A terminal or code call that names a place and is not a simple reader is refused, whatever it does. A place whose
row says `read: False` (the keys) is refused to readers too. A file tool is a reader only when its exact name is in
`READ_TOOLS`; any other tool is judged by every path-like argument it carries (`path_values`).

What this cannot see, and so stays a speed bump: a path built at run time (pieces joined inside a script file, a
variable or a working folder set by an earlier call), a script written to a file and run later, state an earlier
call left in a long-lived shell (a function or a PATH entry that replaces `cat`). The wall for an agent with a
terminal is a separate OS user.

Linear time, bounded work: a text past `MAX_TEXT` characters or `MAX_WORDS` words is not read word by word; it is
refused when it holds a place's name at all (`_coarse`).

Self-contained: imports nothing from Emporia or the rest of the plugin (loaded as a package module or a bare file).
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import unicodedata
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import unquote

MAX_TEXT = 65536        # characters of one text read word by word
MAX_WORDS = 4096        # words of one call read one by one
MAX_DEPTH = 3           # a quoted word that is itself a command line or code is read again, this deep
MAX_RESOLVE = 128       # paths followed through links for one call
MAX_PATTERN = 512       # characters of a glob word matched part by part
MAX_READER = 8192       # characters of a call that may be a simple reader
MAX_VALUES = 2048       # argument values of one tool call read one by one
MAX_ARG_DEPTH = 8       # maps and lists of a tool call read one by one; what lies deeper is read as one text (`_coarse`)
DEEP = "\x00deep"       # the argument name of that text
_EVERY = "\x00every"    # a text that stands for every place (a rest that could not be dumped)
_ANY = "\x01"           # in a path: a part nobody can know (a variable, a substitution, a long brace list)
HELD = "-held"           # added to a place's name: the call names a folder that HOLDS a place nothing reads (the keys)
_TICK = "\x60"          # a backquote (spelled so: Hermes's install scan reads one in a source file as a subshell)

#: Hermes's own file-reading tools (tools/file_tools.py: `read_file`, `search_files`) and the reading tools of the
#: reference filesystem MCP server under the name Hermes gives them (`mcp__filesystem__NAME`). A tool is a reader
#: only by its exact name: a name pattern let a "reader" with an output argument through (review S-4).
READ_TOOLS = frozenset({"read_file", "search_files"} | {"mcp__filesystem__" + name for name in (
    "read_file", "read_text_file", "read_media_file", "read_multiple_files", "list_directory",
    "list_directory_with_sizes", "directory_tree", "search_files", "get_file_info", "list_allowed_directories")})
#: Tools of `READ_TOOLS` that list names and never contents: they may be aimed at a folder holding the keys.
NAMES_ONLY_TOOLS = frozenset("mcp__filesystem__" + name for name in (
    "list_directory", "list_directory_with_sizes", "directory_tree", "get_file_info", "list_allowed_directories"))
#: Hermes's own tools whose arguments are text for a person or a model, not paths (exact names, as `READ_TOOLS`): a value
#: of theirs with a blank in it is prose. A single word is still read as a path, and a `MEDIA:` path in it as a file sent.
TEXT_TOOLS = frozenset(("memory", "send_message", "clarify", "delegate_task", "todo"))
#: Hermes's own tag (`gateway/platforms/base.py:1182-1190`, `MEDIA_TAG_CLEANUP_RE`, and `:1213`, the extension-less one): any case,
#: blanks after the colon, a path in backquotes or quotes (blanks allowed inside), else a run with no blank.
_MEDIA = re.compile(r"MEDIA:\s*(`[^`\n]+`|\"[^\"\n]+\"|'[^'\n]+'|\S+)", re.I)
_MEDIA_QUOTES = "`\"'"
MAX_MEDIA_TAGS = 64     # `MEDIA:` tags of one value read one by one
MEDIA_SPACED = 8        # tokens after a tag, read joined (Hermes accepts an unquoted path with blanks, bounded at 8 tokens)
_PROSE_EDGE = "`\"'*_,;:()[]{}<>"
#: Argument names: a command line, code, the folder a call runs in, and what a tool writes or searches for.
SHELL_KEYS = frozenset({"command", "cmd", "argv"})
CODE_KEYS = frozenset({"code", "script"})
CWD_KEYS = frozenset({"workdir", "cwd"})
CONTENT_KEYS = frozenset({"content", "text", "new_string", "new_str", "old_string", "old_str", "file_text", "patch", "data",
                          "input", "body", "message", "description", "title", "prompt", "query", "pattern", "regex"})


# -- the places ---------------------------------------------------------------------------------------------------------
def _homes() -> tuple[list[str], list[str]]:
    """(the Hermes homes this process may be, the root installs they lie in), each as written and as it resolves."""
    homes: list[str] = []
    for raw in (os.environ.get("HERMES_HOME"), "~/.hermes"):
        if raw:
            path = os.path.normpath(os.path.expanduser(raw.replace("\0", "")))
            homes += [path, os.path.realpath(path)]
    homes = list(dict.fromkeys(homes))
    roots = [os.path.dirname(os.path.dirname(h)) for h in homes if os.path.basename(os.path.dirname(h)) == "profiles"]
    return homes, list(dict.fromkeys(roots))


class _Place:
    __slots__ = ("name", "folder", "read", "above", "ats", "paths", "tails", "tail", "hints", "code", "writable")

    def __init__(self, row: dict, writable: tuple[str, ...]) -> None:
        self.name, self.folder, self.read = str(row["place"]), bool(row["folder"]), bool(row["read"])
        self.above, self.ats = bool(row.get("above")), tuple(str(a).lower() for a in row["at"])
        self.hints, self.code = tuple(row.get("hints") or ()), tuple(tuple(g) for g in row.get("code") or ())
        self.paths: list[str] = []
        self.tails = tuple(str(t).lower() for t in row.get("tails") or ())
        tails = "|".join(re.escape(t).replace(r"\*", "[^/]+") for t in self.tails)       # `*`: one folder name
        self.tail = re.compile(r"(?:^|/)(?:" + tails + r")" + (r"(?:/|$)" if self.folder else r"$")) if tails else None
        self.writable = writable if self.name == "data" else ()

    def frees(self, below: str) -> bool:
        """A path below the folder that a row of `guard_facts.FILES` gives to the agent (none today)."""
        below = below.strip("/")
        return bool(below) and any(fnmatchcase(below, w) or fnmatchcase(below.split("/")[0], w) for w in self.writable)


class Places:
    """The protected places as this process sees them: each row with its paths under every Hermes home, the folders
    that hold it, and the names that give it away. Built once a call (the homes come from the environment)."""

    def __init__(self, rows, writable: tuple[str, ...] = ()) -> None:
        self.homes, self.roots = _homes()
        self._seen: dict[str, frozenset[str]] = {}
        self.rows = [_Place(row, tuple(writable)) for row in rows]
        self.exact: dict[str, list[tuple[_Place, str]]] = {}
        self.under = [h.lower() + "/" for h in self.homes]
        keys_dir = os.environ.get("EMPORIA_KEYS_DIR", "")
        for place, row in zip(self.rows, rows, strict=True):
            for base in [*self.homes, *self.roots]:
                for at in row["at"]:
                    self._add(place, base, posixpath.join(base, at))
            if place.name == "keys" and keys_dir:
                path = os.path.normpath(os.path.expanduser(keys_dir.replace("\0", "")))
                for each in (path, os.path.realpath(path)):
                    self._add(place, "", each)
        self.names = [p.name for p in self.rows]
        self.readable = frozenset(p.name for p in self.rows if p.read)

    def _add(self, place: _Place, base: str, path: str) -> None:
        low = path.lower()
        if low not in place.paths:
            place.paths.append(low)
        self.exact.setdefault(low, []).append((place, "at"))
        if not place.above or not base:
            return
        folder = posixpath.dirname(path)
        while len(folder) > len(base):                       # the folders between the home and the place
            self.exact.setdefault(folder.lower(), []).append((place, "inner"))
            folder = posixpath.dirname(folder)
        self.exact.setdefault(base.lower(), []).append((place, "outer"))      # the home itself
        folder = posixpath.dirname(base)
        while folder and folder != base:                     # and every folder that holds it, up to `/`
            self.exact.setdefault(folder.lower(), []).append((place, "far"))
            base, folder = folder, posixpath.dirname(folder)

    # -- one path ---------------------------------------------------------------------------------------------------
    def plain(self, path: str, cd: bool = False) -> set[str]:
        """The places a plain path names (lower case, absolute or not, already normalized). `cd`: it is where a `cd`
        (or a call's working folder) goes: into the home it names the places there, above the home it names nothing."""
        hits: set[str] = set()
        for place, kind in self.exact.get(path, ()):
            if not place.read:
                hits.add(place.name if kind == "at" else place.name + HELD)      # a holder of the keys, a `cd` into it too
            elif kind in ("at", "inner", "outer") or not cd:
                hits.add(place.name)
        for place in self.rows:
            if place.name in hits:
                continue
            if place.folder:
                for at in place.paths:
                    if path.startswith(at + "/") and not place.frees(path[len(at) + 1:]):
                        hits.add(place.name)
                        break
            m = place.tail.search(path) if place.tail and place.name not in hits else None
            if m and not (
                    place.folder and place.frees(path[m.end():])):
                hits.add(place.name)
        return hits

    def far_only(self, path: str) -> bool:
        """Whether `path` is a folder above the Hermes root and nothing more (`~`, `/`): it holds a place far below."""
        held = self.exact.get(posixpath.normpath(path).lower(), ())
        return bool(held) and all(kind == "far" for _, kind in held)

    def name_words(self) -> frozenset[str]:
        """The names a place or a home is made of (`config.yaml`, `cron`, `plugin-data`, `.hermes`, the profile's name)."""
        words = {part for p in self.rows for text in (*p.ats, *p.tails) for part in text.split("/") if part and part != "*"}
        words |= {os.path.basename(h).lower() for h in self.homes}
        return frozenset(words)

    def behind_variable(self, tail: str) -> set[str]:
        """The places an absolute-looking path names behind a variable nobody can fill (`$Z/abs/home/cron`): the tail as
        a path of its own, and as the end of any place's path or any folder holding one, as if the variable could be any
        start of it (review B-4a)."""
        hits = self.plain(tail)
        if len(tail) > 1:
            for path, held in self.exact.items():
                if path.endswith(tail):
                    for place, kind in held:
                        hits.add(place.name if place.read or kind == "at" else place.name + HELD)
        return hits

    def pattern(self, pat: str) -> set[str]:
        """`_pattern`, remembered for the call (a text repeats its words)."""
        got = self._seen.get(pat)
        if got is None:
            got = frozenset(self._pattern(pat))
            if len(self._seen) < 4096:
                self._seen[pat] = got
        return set(got)

    def _pattern(self, pat: str) -> set[str]:
        """The places a word with a glob or an unknown part can name: one it can match, a path under one, or (a
        place with `above`) a folder that holds one. An unknown start is judged by the names left in the word."""
        hits: set[str] = set()
        literal = re.sub(r"[\x01*?\[\]]", "", pat)
        unknown = _ANY in pat
        cut = min((i for i in (pat.find(c) for c in (_ANY, "*", "?", "[")) if i >= 0), default=len(pat))
        lit = pat[:cut]
        toks = _glob_tokens(pat) if len(pat) <= MAX_PATTERN else None
        segs = pat.split("/") if not unknown and len(pat) <= MAX_PATTERN else None
        for place in self.rows:
            if unknown and any(h in literal for h in place.hints):
                hits.add(place.name)
                continue
            if pat.startswith(_ANY):                     # a relative word in a folder nobody knows (`cd $D; rm -rf plug*`)
                if pat.startswith(_ANY + "/") and _ANY not in pat[2:] and len(pat) <= MAX_PATTERN and _lead_glob(pat[2:], place):
                    hits.add(place.name if place.read else place.name + HELD)
                continue
            for at in place.paths:
                if not (at.startswith(lit) or lit.startswith(at + "/")):
                    continue
                if toks is None or _glob_reaches(toks, at, place.folder, place.read and place.above):
                    hits.add(place.name if place.read or not unknown else place.name + HELD)    # too long to match: its start decides; a variable is no sure name of the keys
                    break
                if not place.read and place.above and _glob_reaches(toks, at, place.folder, True):
                    hits.add(place.name + HELD)          # a glob that can match a folder holding the keys
            if place.name not in hits and place.read and segs and place.tail and _tail_glob(segs, place):
                hits.add(place.name)
        return hits


def refused(found) -> frozenset[str]:
    """The places a call is refused for, by short name: a folder that holds the keys is the keys' refusal when no other place
    is named, and is left to the message of the places it holds otherwise (`rm -rf <home>` gets the folder rule's)."""
    held = {n for n in found if n.endswith(HELD)}
    rest = set(found) - held
    return frozenset(rest or {n[:-len(HELD)] for n in held})


def places(rows, writable: tuple[str, ...] = ()) -> Places:
    return Places(rows, writable)


# -- a glob against a path ----------------------------------------------------------------------------------------------
def _glob_tokens(pat: str) -> list[str]:
    """A glob as tokens: a literal character, `?` (one character of a name), `*` (a run inside a name) and `_ANY` (any
    run, slashes too). A bracket expression is not read as the shell reads it (`[!]x]`, `[]x]`, `[[:alpha:]]`, nested
    classes): from a `[` to the LAST `]` of its path part is one `*`, and a `[` with no `]` after it is a `*` too (the
    careful direction: a class matches one character, a run matches that and more; review B-2)."""
    out: list[str] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "[":
            end = pat.find("/", i)
            last = pat.rfind("]", i + 1, n if end < 0 else end)
            c = "*"
            if last > 0:
                i = last
        if c in ("*", _ANY) and out and out[-1] == c:
            i += 1
            continue
        out.append("*" if c == "*" else "?" if c == "?" else c)
        i += 1
    return out


def _closure(states: set[int], toks: list[str]) -> set[int]:
    todo = list(states)
    while todo:
        s = todo.pop()
        if s < len(toks) and toks[s] in ("*", _ANY) and s + 1 not in states:
            states.add(s + 1)
            todo.append(s + 1)
    return states


def _glob_step(states: set[int], toks: list[str], ch: str) -> set[int]:
    new: set[int] = set()
    for s in states:
        if s >= len(toks):
            continue
        tok = toks[s]
        if tok == _ANY or (tok == "*" and ch != "/"):
            new.add(s)
        elif tok == ch or (tok == "?" and ch != "/"):
            new.add(s + 1)
    return _closure(new, toks)


def _glob_reaches(toks: list[str], path: str, folder: bool, above: bool) -> bool:
    """Whether the glob can match `path`, a path under it (`folder`), or a folder that holds it (`above`). The glob is
    followed along the path once: the work is the path's length times the states alive, at most the glob's length."""
    states = _closure({0}, toks)
    end, last = len(toks), len(path) - 1
    for i, ch in enumerate(path):
        states = _glob_step(states, toks, ch)
        if not states:
            return False
        if above and end in states and i < last and path[i + 1] == "/":
            return True
    if end in states:
        return True
    return folder and bool(_glob_step(states, toks, "/"))


def _name_matches(glob: str, name: str) -> bool:
    toks = _glob_tokens(glob)
    states = _closure({0}, toks)
    for ch in name:
        states = _glob_step(states, toks, ch)
        if not states:
            return False
    return len(toks) in states


def _tail_glob(segs: list[str], place: _Place) -> bool:
    """A glob whose parts can spell one of the place's tails in a home this process does not know
    (`/srv/x/plug*/emporia/f`). Parts of only wildcards do not count: they match nearly everything."""
    for tail in place.tails:
        want = tail.split("/")
        spans = range(len(segs) - len(want) + 1) if place.folder else [len(segs) - len(want)]
        for i in spans:
            if i < 0:
                continue
            window = segs[i:i + len(want)]
            if all(not s.strip("*?[]") for s in window):
                continue
            if all(w == "*" or _name_matches(s, w) for s, w in zip(window, want, strict=True)):
                return True
    return False


def _lead_glob(rel: str, place: _Place) -> bool:
    """A relative word, read as if its folder were a Hermes home: its parts can spell the place's own path there, a
    path under it, or (a place with `above`) a folder on the way to it. A first part of only wildcards does not count:
    it matches nearly everything, and the folder is only a guess."""
    segs = rel.split("/")
    if not segs[0].strip("*?[]"):
        return False
    for at in place.ats:
        want = at.split("/")
        if len(segs) > len(want) and not place.folder or len(segs) < len(want) and not place.above:
            continue
        if all(_name_matches(s, w) for s, w in zip(segs, want, strict=False)):
            return True
    return False


# -- the shell's words --------------------------------------------------------------------------------------------------
class _Word:
    """One shell word: `value` as the shell reads it; `live`, the text of its unquoted and double-quoted parts (where
    the shell still expands) and `bare`, of its unquoted parts only, each with `\\x1f` for what the quotes hid;
    `plain`: no quote or backslash at all; `esc`: a backslash or an ANSI-C quote was used."""
    __slots__ = ("value", "live", "bare", "plain", "esc", "start")

    def __init__(self, value: str, live: str, bare: str, plain: bool, esc: bool, start: int) -> None:
        self.value, self.live, self.bare, self.plain, self.esc, self.start = value, live, bare, plain, esc, start


class _Op:
    """An operator: a separator (`;`, `&&`, `||`, `|`, a line end), a bracket, or a redirect with its `fd`."""
    __slots__ = ("op", "fd")

    def __init__(self, op: str, fd: str = "") -> None:
        self.op, self.fd = op, fd


_RUN = re.compile(r"""[^ \t\r\n'"\\;&|()<>]+""")
_DQ_RUN = re.compile(r'[^"\\]+')
_ANSI_BODY = re.compile(r"(?:[^'\\]|\\.)*", re.S)
_ANSI_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|(.))", re.S)
_HID = "\x1f"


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


def _lex(text: str, groups: bool = True) -> tuple[list, bool]:
    """(the words and operators of a shell text, whether a backslash stood outside a word). Lenient: a quote left open
    ends with the text, and a `#` starts no comment (what follows it is read as words: the careful direction). With
    `groups` a glued extended glob group is one `*` of the word; without, its parentheses are operators (see `_readings`)."""
    loose = "shopt" in text
    toks: list = []
    val: list[str] = []
    live: list[str] = []
    bare: list[str] = []
    state = {"in": False, "plain": True, "esc": False, "start": 0, "stray": False}

    def end() -> None:
        if state["in"]:
            toks.append(_Word("".join(val), "".join(live), "".join(bare), state["plain"], state["esc"], state["start"]))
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
            toks.append(_Op("\n"))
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
            live.append(_HID)
            bare.append(_HID)
        elif c == '"':
            begin(i)
            state["plain"] = False
            bare.append(_HID)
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
                live.append(_HID)
                i += 2
            i += 1
        elif c == "\\":
            nxt = text[i + 1:i + 2]
            if nxt and nxt != "\n":
                begin(i)
                val.append(nxt)
                live.append(_HID)
                bare.append(_HID)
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
                toks.append(_Op(two))
                i += len(two)
            else:
                toks.append(_Op(c))
                i += 1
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
            toks.append(_Op(c, "g" if glued else ""))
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
            toks.append(_Op(text[i:j], fd))
            i = j
    end()
    return toks, bool(state["stray"])


def _readings(text: str) -> list[tuple[list, bool]]:
    """Every reading of a text's words that a shell with and without `extglob` could make of it: the glued glob groups as
    one `*` word each, and (when the text has a `(` at all) their parentheses as operators. A verdict that must hold for
    both is the union of what each names, or the first that is not a reader (a quoted parenthesis hides nothing)."""
    first = _lex(text)
    if "(" not in text:
        return [first]
    return [first, _lex(text, False)]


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
_BRACE_LIST = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")


def _opaque(tok: _Word) -> bool:
    """Whether a word is no plain literal: what the shell makes of it is not what it spells (an expansion in its unquoted or
    double-quoted parts, a glob sign, a brace list or range outside quotes). `bare` holds a glued extended glob group as `*`."""
    return ("$" in tok.live or _TICK in tok.live or any(c in tok.bare for c in "*?[") or bool(_BRACE_LIST.search(tok.bare)))


def _raw_word(tok: _Word, value: str) -> _Raw:
    """An opaque word as the statement carries it: its expanding parts bare, except a word that is one double-quoted piece
    (`"$x"`), which keeps its quotes so a reader can tell that it is one word."""
    if tok.bare == _HID and tok.live != _HID and '"' not in value and "\\" not in value:
        return _Raw('"' + value + '"')
    return _Raw(_UNSAFE_RAW.sub(r"\\\1", value))


def _commands(toks: list, out: list[str], depth: int) -> None:
    cur: list[str] = []
    state = {"start": True, "skip": False, "array": False, "coproc": False}
    last = ""                                                # the last word read (what a glued parenthesis follows)
    outer: list[list[str]] = []                              # the commands that a backquote pair is inside of

    def flush() -> None:
        if cur:
            out.append(" ".join(w if isinstance(w, _Raw) else shlex.quote(w) for w in cur))
            cur.clear()
        state["start"] = True

    for tok in toks:
        if len(out) > MAX_COMMANDS:
            return
        if isinstance(tok, _Op):
            if tok.op == "(" and tok.fd and last.endswith("="):
                cur.clear()                                  # `x=(a b)`: an array's words are no command
                state["array"] = True
            elif tok.op == "(" and tok.fd and last not in _KEEPS_START and not last.endswith(("$", "<", ">")):
                last = ""                                    # `print(`, `f(`: a call's or a definition's parenthesis, no command starts
            elif tok.op in _SEPARATORS:
                state["array"] = False
                state["skip"] = False                        # `<(` and `>(` start a command: the redirect's "target" is the command
                flush()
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
        if state["start"] and value in _KEEPS_START:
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
            cur.append(_raw_word(tok, value) if not (opens or closes) and _opaque(tok) else value)
            state["start"] = False
        if closes and outer:
            flush()
            cur[:] = outer.pop()
            state["start"] = False
    flush()
    while outer:                                             # a backquote left open
        cur[:] = outer.pop()
        flush()


#: Set by `key_guard` from `_shell.line_readings` (this file imports no sibling).
join_lines = None


def command_statements(text: str, depth: int = 0) -> list[str]:
    """Every command of a shell text, one text each, wherever the shell starts one: after a separator or a line end, a
    parenthesis or brace, a negation, a control word (then, else, do, if, while, time), a case arm, and inside a command
    substitution or a backquote pair (also inside double quotes). The words are as the shell reads them, re-quoted, so the
    text splits to the same words."""
    out: list[str] = []
    if not isinstance(text, str):
        return out
    for reading in (join_lines(text) if join_lines else (text,)):
        for toks, _ in _readings(reading[:MAX_TEXT]):
            _commands(toks, out, depth)
    return out


# -- names_protected ----------------------------------------------------------------------------------------------------
_SEPARATORS = frozenset({";", "&&", "||", "|", "|&", "&", "\n", "(", ")", ";;"})
#: Words after which a statement's command word still follows: the shell's control words and an assignment.
_KEEPS_START = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "{", "time", "coproc"})
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
#: The home forms filled from the environment the hook sees: `$HOME`, `${HOME}`, `$HERMES_HOME` and `${...}` with the name
#: of either at its start, in every parameter-expansion form (`:-d`, `:=d`, `:?`, `:?msg`, `:+x`, `#x`, `%x`, `/a/b`,
#: `@Q`, and `${!NAME}`): a form nobody can work out is read as the home itself (the careful direction), one level of
#: `${...}` inside it allowed. Any other variable, substitution or `${...}` is a part nobody can know.
HOME_FORM_SOURCE = (r"\$(?:(HOME|HERMES_HOME)(?![A-Za-z0-9_])"
                    r"|\{!?(HOME|HERMES_HOME)(?![A-Za-z0-9_])(?:[^{}]|\$\{[^{}]*\})*\})")
_HOME_FORM = re.compile(HOME_FORM_SOURCE)
_PROC = re.compile(r"/proc/(?:self|thread-self|\d+|\*)/(?:cwd|root)(?:/(.*))?$", re.S)
_UNKNOWN = re.compile(r"\$\{[^}]*\}?|\$[A-Za-z_]\w*|\$[0-9@*#?$!-]|\$")
_BRACE = re.compile(r"\{([^{}]*)\}")
_GLOB_CHARS = re.compile(r"[\x01*?\[]")
_ESCAPES = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|([0-7]{3}))")
#: Interpreters: when one is a word of the call, the call's quoted text is code, and code that holds the name pieces
#: of a place names it (`os.path.join(h, 'plugin-data', 'emporia')`). Kept as data: a word list, not a pattern.
_INTERPRETERS = frozenset(("python ipython pypy node nodejs deno bun ruby irb perl php lua rscript julia osascript tclsh "
                           "groovy jshell awk gawk mawk nawk sh bash zsh dash ksh fish eval").split())
_SHELLS = frozenset("sh bash zsh dash ksh fish eval".split())
_VERSIONED = re.compile(r"[\d.]+$")
_SQUASH = re.compile(r"[\s'\"+\\,]")
_NET_QUOTES = re.compile(r"['\"\\]")
_NET_SLASHES = re.compile(r"/(?:\.?/)+")
_RESCAN = re.compile(r"[\s;|&()<>'\"\x60]")
_CODEISH = re.compile(r"[^\w./~:@%+=,-]")
_COARSE_WORD = re.compile(r"[^\s'\"<>|;&()=,:\x60]+")      # split first, then keep the words that hold a glob sign (one pattern with a `*` in the middle is quadratic)
_COARSE_SIGN = re.compile(r"[*?\[{$~]")


#: A home variable with a parameter-expansion operator (`${HERMES_HOME%s}`, `${HOME#/}`, `${EMPORIA_KEYS_DIR:-x}`) or an indirection
#: (`${!X}`, `${!X*}`: any name), with the word characters glued after it. What the shell makes of one is not known (`%s` takes a letter off
#: the home, and the word's own `s` puts it back), so the whole piece up to the next slash is read as the home itself: the word then names
#: the places under it as a bare `$HERMES_HOME` does.
_OPERATOR_FORM = re.compile(r"\$\{(?:!|(?:HOME|HERMES_HOME|EMPORIA_KEYS_DIR)(?![A-Za-z0-9_]))(?:[^{}]|\$\{[^{}]*\})*\}[^/\s'\"]*")
_SIMPLE_HOME = re.compile(r"\$\{(?:HOME|HERMES_HOME)\}")


def _fill(piece: str) -> str:
    """A word with the home forms filled in, and every other variable as `_ANY` (before the word is cut into pieces:
    a `${A:-x}` holds a `:` of its own)."""
    if "$" not in piece:
        return piece

    def operator(m: re.Match) -> str:
        if _SIMPLE_HOME.match(m.group()):
            return m.group()
        return os.path.expanduser("~") if m.group().startswith("${HOME") else os.environ.get("HERMES_HOME", "") or os.path.expanduser("~")
    piece = _OPERATOR_FORM.sub(operator, piece)

    def home(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        value = os.path.expanduser("~") if name == "HOME" else os.environ.get("HERMES_HOME", "")
        return value or _ANY
    return _UNKNOWN.sub(_ANY, _HOME_FORM.sub(home, piece))


def _braces(piece: str) -> list[str]:
    """The words a brace list makes of `piece` (at most 16), else the list as a part nobody can know."""
    if "{" not in piece:
        return [piece]
    done, todo = [], [piece]
    while todo:
        if len(done) + len(todo) > 16:
            return [_BRACE.sub(_ANY, piece)]
        word = todo.pop()
        m = _BRACE.search(word)
        if m is None or ("," not in m.group(1) and ".." not in m.group(1)):
            done.append(word if m is None else word[:m.start()] + "\x02" + m.group(1) + "\x03" + word[m.end():])
        elif ".." in m.group(1) and "," not in m.group(1):
            done.append(word[:m.start()] + _ANY + word[m.end():])            # a range: {1..9}
        else:
            todo += [word[:m.start()] + item + word[m.end():] for item in m.group(1).split(",")]
    return [w.replace("\x02", "{").replace("\x03", "}") for w in done]


def _pieces(word: str) -> list[str]:
    """The paths a word can carry: itself, each side of a backquote, a value after `=` (`of=P`, `--file=P`, `Q=P`),
    the parts of a `host:path` or a list, a value glued to a short flag (`-oP`), a `file://` path, a `%2D` spelling."""
    out = [word]
    if _TICK in word:
        out += [p for p in word.split(_TICK) if p]
    for p in list(out):
        if "=" in p and not p.startswith("="):
            out.append(p.split("=", 1)[1])
        if p.startswith("-") and not p.startswith("--") and len(p) > 2:
            out.append(p[2:])
        for sep in (":", ","):
            if sep in p:
                out += [q for q in p.split(sep, 8) if q]
        if len(out) > 24:
            break
    more = []
    for p in out:
        q = p.strip("()[]{};,'\"@<>")
        if q.lower().startswith("file://"):
            q = q[7:]
            q = q[q.find("/"):] if "/" in q else q
        if "%" in q:
            q = unquote(q)
        if q != p:
            more.append(q)
    return list(dict.fromkeys(out + more))[:32]


def _normal_pattern(pat: str) -> str:
    """A glob path with `//`, `/./` and `..` undone; a `..` after a part nobody can know leaves only what is known."""
    if ".." in pat.split("/"):
        cut = pat.find(_ANY)
        if cut >= 0 and ".." in pat[cut:].split("/"):
            pat = pat[:cut + 1]
    lead = "/" if pat.startswith("/") else ""
    out: list[str] = []
    for seg in pat.split("/"):
        if seg in ("", "."):
            continue
        if seg == ".." and out and out[-1] != ".." and _ANY not in out[-1]:
            out.pop()
        elif seg != ".." or not lead:
            out.append(seg)
    return lead + "/".join(out)


class _Scan:
    """One call's reading: the places named so far, the folders a relative word may be relative to, and the budgets."""

    def __init__(self, table: Places, cwd_hint: str) -> None:
        self.table, self.hits = table, set()
        # No folder given: the command's folder is not known. It is NOT this process's own (the gateway runs in the
        # Hermes home, the terminal does not: review F1), so a relative word is judged by what it spells and by the
        # `cd` before it, and never resolved on the disk.
        hint = os.path.normpath(os.path.expanduser(cwd_hint.replace("\0", ""))) if cwd_hint else ""
        self.hint = hint
        self.bases = [hint]
        self.unknown_cwd = False
        self.words, self.resolves, self.bare_resolves, self.interp = 0, MAX_RESOLVE, MAX_RESOLVE // 4, False
        self.inner, self.lang = False, ""                    # reading a word's inside; the interpreter named last
        self.codeish: list[str] = []
        for each in dict.fromkeys((hint, os.path.realpath(hint))) if hint else ():
            self.word(each, cd=True)                         # a working folder is read exactly as a leading `cd` (review S-2)

    # -- one word -----------------------------------------------------------------------------------------------------
    def word(self, word: str, cd: bool = False) -> None:
        whole = _fill(word)
        for piece in _pieces(whole):
            if not piece or len(piece) > 4096 or (piece.startswith("-") and "/" not in piece):
                continue
            if piece in ("/", "~") and self.inner and self.lang not in _SHELLS:
                continue                                     # inside code that is no shell's: a division, a match
            if piece != whole and not piece.strip("/"):
                continue                                     # `IFS=/`, `host:/`, `file://`: no path of this disk's top
            if piece.startswith("~"):
                piece = os.path.expanduser(piece)
            for each in _braces(piece):
                self.piece(each, cd)

    def piece(self, p: str, cd: bool) -> None:
        table = self.table
        wild = bool(_GLOB_CHARS.search(p))
        if p.startswith(_ANY):
            self.hits |= table.pattern(_normal_pattern(p).lower())
            tail = p.lstrip(_ANY)
            tail = os.path.expanduser(tail) if tail.startswith("~") else tail
            if tail.startswith("/") and _ANY not in tail and len(tail) <= 1024:
                self.hits |= table.behind_variable(_normal_pattern(tail).lower())
            return
        cands = [p] if p.startswith("/") else [posixpath.join(b, p) for b in self.bases]
        if not p.startswith("/") and self.unknown_cwd:
            self.hits |= table.pattern((_ANY + "/" + _normal_pattern(p)).lower())
        for cand in cands:
            if wild:
                self.hits |= table.pattern(_normal_pattern(cand).lower())
                continue
            if ".." in cand and cand.startswith("/") and len(cand) <= 1024 and "\n" not in cand and self._may_resolve(True):
                self.hits |= table.plain(os.path.realpath(cand).lower(), cd)    # a link, then `..`: the kernel's reading (B-4b)
            path = posixpath.normpath(cand)
            path = "/" + path.lstrip("/") if path.startswith("//") else path
            m = _PROC.match(path)
            if m and m.group(1):                             # a process's own folder or root, then a rest: where it leads is not known here
                rest = _normal_pattern(m.group(1))
                self.hits |= table.pattern((_ANY + "/" + rest).lower()) | table.behind_variable("/" + rest.lower())
            found = table.plain(path.lower(), cd)
            if not found and path.startswith("/") and len(path) <= 1024 and "\n" not in path and self._may_resolve("/" in p):
                real = os.path.realpath(path)                               # where a link leads (never a walk)
                if real != path:
                    found = table.plain(real.lower(), cd)
            self.hits |= found

    def _may_resolve(self, pathlike: bool) -> bool:
        """The budget of paths followed through links: words with a slash first, bare words from a smaller one."""
        if pathlike and self.resolves > 0:
            self.resolves -= 1
            return True
        if not pathlike and self.bare_resolves > 0:
            self.bare_resolves -= 1
            return True
        return False

    # -- a text -------------------------------------------------------------------------------------------------------
    def shell(self, text: str, depth: int = 0) -> None:
        """Read `text` as shell words. A `cd` moves the folder later relative words are judged in (the last three are
        kept, with the call's own); a word that holds a space or a separator is read again as a text of its own."""
        for toks, _ in _readings(text):
            if self.words > MAX_WORDS:
                return
            self._shell_words(text, toks, depth)

    def _shell_words(self, text: str, toks: list, depth: int) -> None:
        start, cd = True, False
        for tok in toks:
            if isinstance(tok, _Op):
                if tok.op in _SEPARATORS:
                    if cd:
                        self.go_home()
                    start, cd = True, False
                continue
            self.words += 1
            if self.words > MAX_WORDS:
                self.hits |= _coarse(text[tok.start:], self.table, self.hint)
                return
            value = tok.value
            if cd:
                if value.startswith("-") and value != "-":
                    continue                                 # `cd -P DIR`, `cd -- DIR`
                self.word(value, cd=True)
                self.move(value)
                cd = False
                continue
            if start and tok.plain and value in ("cd", "pushd"):
                cd, start = True, False
                continue
            if start and tok.plain and value == "popd":
                self.unknown_cwd = True
            if not (start and (value in _KEEPS_START or _ASSIGNMENT.match(value))):
                start = False
            self.word(value)
            base = _VERSIONED.sub("", value.rsplit("/", 1)[-1].lower())
            if base in _INTERPRETERS:
                self.interp, self.lang = True, base
            if depth == 0 and (not tok.plain or _CODEISH.search(value)):
                self.codeish.append(value)
            if _RESCAN.search(value):
                if depth < MAX_DEPTH:
                    was, self.inner = self.inner, True
                    self.shell(value, depth + 1)
                    self.inner = was
                else:                                        # quoted deeper than the cap: any place in it is named (review S-3)
                    self.hits |= _coarse(value, self.table, self.hint)
        if cd:
            self.go_home()

    def go_home(self) -> None:
        self.bases = [self.hint, *self.bases[1:][-2:], os.path.expanduser("~")]      # a `cd` with no folder goes home

    def move(self, target: str) -> None:
        filled = os.path.expanduser(_fill(target))
        if target == "-" or _GLOB_CHARS.search(filled) or "{" in filled:
            self.unknown_cwd = True
            return
        here = posixpath.normpath(posixpath.join(self.bases[-1], filled))
        self.bases = [self.hint, *self.bases[1:][-2:], here]

    def code(self, text: str) -> None:
        """Interpreter code that holds every name piece of one of a place's groups names the place, however the
        pieces are joined (`'plugin-' + 'data'`, `os.path.join(h, 'plugin-data', 'emporia')`, a `\\x2d`)."""
        squashed = _SQUASH.sub("", _unescaped(text).lower())
        for place in self.table.rows:
            if any(all(piece in squashed for piece in group) for group in place.code):
                self.hits.add(place.name)

    def nets(self, text: str) -> None:
        """A place's own path, or its tail, anywhere in the text with its quotes and backslashes taken out: a path
        inside a string of code, a home with a space in it, a word the splitting above cut another way."""
        flat = _NET_SLASHES.sub("/", _NET_QUOTES.sub("", text.lower()))
        for place in self.table.rows:
            if place.name in self.hits or place.writable:
                continue
            if any(at in flat for at in place.paths) or any(t in flat for t in place.tails if "*" not in t):
                self.hits.add(place.name)


def _unescaped(text: str) -> str:
    """`\\x2d`, `\\u002d` and `\\055` (a code string's escapes) as the characters they stand for."""
    if "\\" not in text:
        return text

    def char(m: re.Match) -> str:
        code = m.group(1) or m.group(2)
        value = int(code, 16) if code else int(m.group(3), 8)
        return chr(value) if 0 < value < 0x110000 else m.group()
    return _ESCAPES.sub(char, text)


def _coarse(text: str, table: Places, hint: str) -> set[str]:
    """What a text too long to read word by word names: a place whose path, tail, hint or holding folder is in it at
    all, and a glob or variable word whose literal start can lead to one. One pass over the text for each name."""
    low = text.lower()
    flat = _NET_QUOTES.sub("", low)
    hits: set[str] = set()
    for place in table.rows:
        names = [*place.paths, *place.hints, *place.tails]
        if place.above:
            names += [path for path, held in table.exact.items() if any(p is place and kind != "far" for p, kind in held)]
        if any(name in flat for name in names):
            hits.add(place.name)
    seen = 0
    for m in _COARSE_WORD.finditer(low):
        if not _COARSE_SIGN.search(m.group()):
            continue
        seen += 1
        if seen > MAX_WORDS:
            return hits | {table.names[-1]}                  # more such words than the cap: refused as the last place
        word = os.path.expanduser(_fill(m.group()))
        cut = _GLOB_CHARS.search(word.replace("{", _ANY))
        lit = word[:cut.start()] if cut else word
        if not lit.startswith("/"):
            lit = posixpath.join(hint.lower(), lit)
        for place in table.rows:
            if any(at.startswith(lit) or lit.startswith(at + "/") for at in place.paths):
                hits.add(place.name)
    return hits


def settle(found, ok: bool) -> frozenset[str]:
    """`found` (the places a call names) with the keys' holders settled: a call that names only a folder holding the keys
    passes when the whole call is a keys-safe reader (`ok`: `_keys_safe`, names or a flat read of given files). Otherwise
    the holder stays in the set under its own name (`keys-held`), which `refused` turns into the keys' refusal."""
    return frozenset(n for n in found if not (ok and n.endswith(HELD)))


def _variants(text: str):
    """The text as written, with its compatibility characters folded (NFKC: a full-width letter), and with a code
    string's escapes decoded."""
    yield text
    seen = {text}
    for each in (unicodedata.normalize("NFKC", text), _unescaped(text)):
        if each not in seen:
            seen.add(each)
            yield each


def named(text: str, table: Places, cwd_hint: str = "", code: bool = False) -> frozenset[str]:
    """The places a terminal text (or, `code`, a text of code) names."""
    if not isinstance(text, str) or not text.strip():
        return frozenset()
    text = text.replace("\0", " ")                           # no path or shell word holds a NUL
    scan = _Scan(table, cwd_hint)
    if len(text) > MAX_TEXT:
        return frozenset(scan.hits | _coarse(text, table, scan.hint))
    for each in _variants(text):
        scan.bases, scan.unknown_cwd, scan.words = [scan.hint], False, 0
        scan.inner, scan.lang = code, "code" if code else ""
        scan.shell(each)
        scan.nets(each)
        if code:
            scan.code(each)
    if scan.interp and not code:
        scan.code(" , ".join(scan.codeish))
    return frozenset(scan.hits)


def names_protected(text: str, table: Places, cwd_hint: str = "") -> bool:
    """Whether a terminal text names any protected place, in any form (see the module's text)."""
    return bool(named(text, table, cwd_hint))


# -- simple_reader ------------------------------------------------------------------------------------------------------
def _row(short: str = "", valued: str = "", long: str = "", long_valued: str = "", operands: int = -1,
         numeric: bool = False, free: bool = False, check: str = "") -> dict:
    return {"short": frozenset(short), "valued": frozenset(valued), "long": frozenset("--" + w for w in long.split()),
            "long_valued": frozenset("--" + w for w in long_valued.split()), "operands": operands, "numeric": numeric,
            "free": free, "check": check}


_HASHES = _row("bt", long="binary text tag")
_GREP = _row("nirRlLcEFGPvwxhHoqsIazU", "ABCem",
             "line-number ignore-case recursive dereference-recursive files-with-matches files-without-match count "
             "extended-regexp fixed-strings basic-regexp perl-regexp invert-match word-regexp line-regexp no-filename "
             "with-filename only-matching quiet silent no-messages text color colour null-data",
             "color colour include exclude exclude-dir after-context before-context context regexp max-count")
#: THE table of plain readers: the command word, and for each the only flags it may carry. `short`: letters that
#: take no value (they may be bundled, `-la`); `valued`: letters whose value is the rest of the word or the next
#: word; `long`: long flags, spelled in full (GNU's unique-prefix forms are not read: `--o` is no flag here);
#: `long_valued`: long flags with `=VALUE` or the next word; `operands`: how many plain operands at most (-1: any);
#: `numeric`: `-50` is a count; `free`: every word is an operand (`test`, `echo`); `check`: one more test by name.
#: `find` and `tar` are here by their own grammars (`check`, below): `find` with search tests only, `tar` in create mode
#: only and writing to a file that names no protected place.
#: Left out on purpose, whatever their flags: `less`, `more`, `xxd`, `tee`, `awk`, `xargs`, `parallel`,
#: `git`, `ag`, `ack`, `zgrep`, every shell and interpreter, `cd`, `export`, and every wrapper (`env`,
#: `command`, `builtin`, `exec`, `time`, `nohup`).
READERS = {
    "cat": _row("nAbsETvet", long="number show-all number-nonblank squeeze-blank show-ends show-tabs show-nonprinting"),
    "tac": _row("br", "s"),
    "nl": _row("p", "bnwsvihfl"),
    "head": _row("qvz", "nc", "quiet silent verbose zero-terminated", "lines bytes", numeric=True),
    "tail": _row("qvzfF", "nc", "quiet silent verbose zero-terminated follow retry", "lines bytes follow pid", numeric=True),
    "grep": _GREP, "egrep": _GREP, "fgrep": _GREP,
    "rg": _row("nilcFvwSsNHIuUx", "eABCgtm",
               "line-number ignore-case smart-case case-sensitive files-with-matches count fixed-strings invert-match "
               "word-regexp hidden no-ignore files no-heading heading no-line-number with-filename no-filename "
               "line-regexp multiline",
               "regexp after-context before-context context glob type max-count max-depth color"),
    "ls": _row("laAhR1dtrSFGgopisnUXcu",
               long="all almost-all human-readable recursive directory color colour group-directories-first classify si "
                    "full-time reverse size inode numeric-uid-gid no-group",
               long_valued="color colour time-style sort"),
    "wc": _row("lwcmL", long="lines words bytes chars max-line-length"),
    "stat": _row("Lft", "c", "dereference file-system terse", "format printf"),
    "file": _row("biLhk", long="brief mime mime-type mime-encoding dereference no-dereference keep-going"),
    "du": _row("shackmbLx", "d", "summarize human-readable all total apparent-size si bytes one-file-system", "max-depth"),
    "df": _row("hkmTPi", long="human-readable portability inodes print-type"),
    "md5sum": _HASHES, "sha1sum": _HASHES, "sha256sum": _HASHES, "sha512sum": _HASHES,
    "diff": _row("urqNswbBiyac", "U",
                 "unified recursive brief new-file report-identical-files ignore-all-space ignore-space-change "
                 "ignore-blank-lines ignore-case side-by-side text color", "unified color"),
    "cmp": _row("slb", "ni", "silent quiet verbose print-bytes"),
    "cut": _row("sz", "dfcb", "only-delimited complement zero-terminated", "delimiter fields characters bytes output-delimiter"),
    "sort": _row("nrufhVbgMRszcCdim", "kt",
                 "numeric-sort reverse unique ignore-case human-numeric-sort version-sort stable check merge "
                 "ignore-leading-blanks dictionary-order general-numeric-sort month-sort zero-terminated",
                 "key field-separator"),
    "uniq": _row("cdui", "fsw", "count repeated unique ignore-case", "skip-fields skip-chars check-chars", operands=1),
    "tr": _row("dscCt", long="delete squeeze-repeats complement truncate-set1", operands=2),
    "column": _row("tx", "sc", "table", "separator"),
    "fold": _row("sb", "w", "spaces bytes", "width"),
    "paste": _row("sz", "d", "serial", "delimiters"),
    "comm": _row("123z"),
    "rev": _row(),
    "strings": _row("a", "nt", "all", "bytes radix"),
    "od": _row("cbxodv", "AtjNw"),
    "hexdump": _row("Ccbdoxv", "ns"),
    "zcat": _row(), "bzcat": _row(), "xzcat": _row(),
    "tree": _row("adfhpsugDC", "LIP", "dirsfirst noreport"),
    "jq": _row("rcesSMCnajR", long="raw-output compact-output exit-status slurp sort-keys monochrome-output color-output "
                                   "null-input ascii-output join-output raw-input tab stream seq",
               long_valued="indent", check="jq"),
    "yq": _row("rPCMeNyY", long="raw-output prettyPrint colors no-colors exit-status no-doc yaml-output unwrapScalar",
               long_valued="output-format", check="yq"),
    "sed": _row("nEr", "e", "quiet silent regexp-extended", "expression", check="sed"),
    "echo": _row(free=True), "printf": _row(free=True, check="printf"),
    "test": _row(free=True), "[": _row(free=True),
    "true": _row(operands=0), "false": _row(operands=0), "pwd": _row("LP", operands=0),
    "whoami": _row(operands=0), "id": _row("ugnGr", operands=1),
    "date": _row("uR", "dr", "utc rfc-email", "date iso-8601 rfc-3339 reference"),
    "sleep": _row(operands=1, check="sleep"),
    "basename": _row("az", "s"), "dirname": _row("z"),
    "realpath": _row("emLPqsz", long="canonicalize-existing canonicalize-missing logical physical quiet strip no-symlinks",
                     long_valued="relative-to relative-base"),
    "readlink": _row("femnqsvz", long="canonicalize canonicalize-existing canonicalize-missing no-newline"),
    "find": _row(check="find"), "tar": _row(check="tar"), "cp": _row(check="cp"),
}
#: `find`: what it may carry. Tests with one value, tests with none, the operators, and the options that come before
#: the paths. Nothing that deletes, runs a command, or writes a file (`-delete`, `-exec` and its kin, `-fprint*`, `-fls`,
#: `-printf`) is in any list: a word not here ends it.
_FIND_VALUED = frozenset("-name -iname -path -ipath -type -maxdepth -mindepth -mtime -mmin -size -newer -printf".split())
_FIND_PLAIN = frozenset("-empty -print -print0 ! -not -o -a ( )".split())
_FIND_LEAD = frozenset(("-L", "-H", "-P"))
#: `tar` in create mode: the letters of a cluster (`czf`, `-czf`), and the long flags.
_TAR_LETTERS = frozenset("czjJvf")
#: A sed script that only prints: an address or two (`N`, `$`, `N,M`, `N,+M`, `/re/`) and `p`. No `w`, `e`, `s`, `r`.
_SED_RE = r"/(?:[^/\\\n]|\\[^\n])*/"
_SED_PRINT = re.compile(r"(?:(?:\d+|\$|" + _SED_RE + r")(?:,(?:\d+|\$|\+\d+|" + _SED_RE + r"))?)?p")
#: yq expressions that read another file or run something, in any spelling of the two yq programs.
_YQ_REACH = re.compile(r"load|system|exec|eval-all|env", re.I)
_SLEEP = re.compile(r"\d+(?:\.\d+)?[smhd]?")
#: The redirects a simple reader may carry: its output or errors to /dev/null, and its errors onto its output.
_NULL = "/dev/null"
#: An environment name whose assignment changes which program a command word runs or what a shell reads first.
_ENV_HAZARD = re.compile(r"(?<![A-Za-z0-9_])(?:PATH|CDPATH|BASH_ENV|ENV)=")
_CONTROL = re.compile("[" + "".join(re.escape(chr(n)) for n in (*range(9), *range(11, 32), 127)) + "]")   # all but tab, newline
#: The home variable written plainly (no operator, no indirection): the only `$` a simple reader's word may hold.
_HOME_SIMPLE = re.compile(r"\$(?:HOME|HERMES_HOME)(?![A-Za-z0-9_])|\$\{(?:HOME|HERMES_HOME)\}")
_DEFINES = frozenset({"function", "alias"})


def _plain_word(word: _Word) -> bool:
    """A word the shell leaves as written: no backslash, no ANSI-C quote, no backquote, no `$` but the home forms,
    no brace, no comment sign, and no glob that starts the word (one that expands to a name with a leading `-`)."""
    if word.esc or _TICK in word.live or "$" in _HOME_SIMPLE.sub("", word.live):
        return False
    bare = _HOME_SIMPLE.sub("", word.bare)
    if ("{" in bare or "}" in bare) and not _brace_ok(bare):
        return False
    return not (bare[:1] in ("*", "?", "[", "#") and word.value != "[")


def _reader_args(spec: dict, words: list[_Word]):
    """(operands, option values, flags seen) of a reader's words by its row, or None when a word is no flag of it."""
    operands: list[str] = []
    values: list[tuple[str, str]] = []
    seen: set[str] = set()
    if spec["free"]:
        return [w.value for w in words], values, seen
    i, opts = 0, True
    while i < len(words):
        w = words[i].value
        if opts and w == "--":
            opts = False
        elif opts and w.startswith("--"):
            name, eq, value = w.partition("=")
            if eq:
                if name not in spec["long_valued"]:
                    return None
            elif name in spec["long"]:
                seen.add(name)
                i += 1
                continue
            elif name in spec["long_valued"] and i + 1 < len(words):
                i += 1
                value = words[i].value
            else:
                return None
            seen.add(name)
            values.append((name, value))
        elif opts and w.startswith("-") and len(w) > 1:
            if not (spec["numeric"] and w[1:].isdigit()):
                j = 1
                while j < len(w):
                    c = w[j]
                    if c in spec["short"]:
                        seen.add(c)
                        j += 1
                    elif c in spec["valued"]:
                        value = w[j + 1:]
                        if not value:
                            if i + 1 >= len(words):
                                return None
                            i += 1
                            value = words[i].value
                        seen.add(c)
                        values.append((c, value))
                        break
                    else:
                        return None
        else:
            operands.append(w)
        i += 1
    return operands, values, seen


def _find_ok(args: list[str]) -> bool:
    """`find` with search tests only: paths (and `-L -H -P`) first, then tests, operators and their values."""
    i, n = 0, len(args)
    while i < n and (args[i] in _FIND_LEAD or not (args[i][:1] == "-" or args[i] in ("!", "(", ")"))):
        i += 1
    while i < n:
        w = args[i]
        if w in _FIND_VALUED:
            if i + 1 >= n:
                return False
            i += 2
        elif w in _FIND_PLAIN:
            i += 1
        else:
            return False
    return True


def _tar_file(args: list[str]) -> tuple[str | None, bool]:
    """(the archive file, ok) of `tar` in create mode with only `c z j J v f`, `--create`, `-f FILE`, `--file=FILE`, and
    plain member names; (None, False) for anything else. A call with no file writes to a default device: not ok."""
    create, out, i, n = False, None, 0, len(args)
    while i < n:
        w = args[i]
        letters = ""
        if w == "--create":
            create = True
        elif w.startswith("--file="):
            if out is not None:
                return None, False
            out = w[7:]
        elif w.startswith("--"):
            return None, False
        elif w[:1] == "-" and w != "-":
            letters = w[1:]
        elif i == 0:
            letters = w                                      # the old spelling: `czf FILE members`
        elif w[:1] == "@":
            return None, False
        if letters:
            if not set(letters) <= _TAR_LETTERS or letters.count("f") > 1:
                return None, False
            if "f" in letters:
                if letters[-1] != "f" or i + 1 >= n or out is not None:
                    return None, False
                i += 1
                out = args[i]
            create = create or "c" in letters
        i += 1
    return (out, True) if create and out else (None, False)


def _reader_statement(words: list[_Word], table=None, cwd_hint: str = "", only=None) -> bool:
    head = words[0]
    spec = READERS.get(head.value) if head.plain else None
    if spec is None or not all(_plain_word(w) for w in words) or any(w.value in _DEFINES for w in words):
        return False
    if only is not None and not _keys_safe(head.value, spec, words[1:]):
        return False
    if spec["check"] == "cp":
        return _cp_ok(words, table, cwd_hint)
    if spec["check"] == "find":
        return _find_ok([w.value for w in words[1:]])
    if spec["check"] == "tar":
        out, ok = _tar_file([w.value for w in words[1:]])
        return ok and table is not None and not named(out, table, cwd_hint)
    parsed = _reader_args(spec, words[1:])
    if parsed is None:
        return False
    operands, values, seen = parsed
    if 0 <= spec["operands"] < len(operands):
        return False
    check = spec["check"]
    if check == "sed":
        scripts = [v for k, v in values if k in ("e", "--expression")]
        if not scripts:
            if not operands:
                return False
            scripts = operands[:1]
        return bool(seen & {"n", "--quiet", "--silent"}) and all(_SED_PRINT.fullmatch(s) for s in scripts)
    if check == "yq":
        if operands and operands[0] in ("e", "eval"):
            operands = operands[1:]
        return not any(_YQ_REACH.search(w.value) for w in words[1:]) and not any(
            o in ("ea", "eval-all", "shell-completion", "completion") for o in operands[:1])
    if check == "jq":
        return bool(operands)
    if check == "printf":
        return bool(operands) and not operands[0].startswith("-")
    if check == "sleep":
        return bool(operands) and bool(_SLEEP.fullmatch(operands[0]))
    return True


#: What a call over a folder that holds the keys may carry (review B-3): a reader that prints names (`NAMES_ONLY`), or
#: one that reads only the files it is given and cannot walk a folder (everything in `READERS` but the walkers below, and
#: `grep` or `diff` without a recursion flag). A reader that can walk a folder, or that is no reader, is refused there.
NAMES_ONLY = frozenset("ls stat du df tree find test [ realpath readlink basename dirname echo printf true false pwd "
                       "whoami id date sleep".split())
_WALKERS = frozenset(("rg", "tar"))
_RECURSION = frozenset(("r", "R", "--recursive", "--dereference-recursive"))


def _keys_safe(name: str, spec: dict, words: list[_Word]) -> bool:
    if name in NAMES_ONLY or name == "cp":                   # `cp`: `_cp_ok` takes no source that holds the keys
        return True
    if name in _WALKERS:
        return False
    parsed = _reader_args(spec, words)
    return parsed is not None and not parsed[2] & _RECURSION


_CONTROL_WORDS = frozenset(("if", "then", "else", "elif"))
_BRACE_ITEM = re.compile(r"[\w.@%+=:/~-]*")
_BRACE_GROUP = re.compile(r"\{([^{}]*)\}")


def _strip_control(statement: list[_Word], ifs: int):
    """(the statement without its leading `if`, `then`, `else`, `elif` or a lone `fi`, the open `if`s) or None."""
    while statement and statement[0].plain:
        word = statement[0].value
        if word == "if":
            ifs += 1
        elif word in _CONTROL_WORDS:
            if not ifs:
                return None
        elif word == "fi":
            if not ifs or len(statement) > 1:
                return None
            ifs -= 1
        else:
            break
        statement = statement[1:]
    return statement, ifs


def _cd_target(statement: list[_Word], here: str):
    """The folder after `cd [-P|-L] [--] PLAINWORD`, or None when the statement is anything else."""
    words = [w for w in statement[1:] if w.value not in ("-P", "-L", "--")]
    if len(words) != 1 or len(statement) > 4 or not all(_plain_word(w) for w in statement):
        return None
    target = os.path.expanduser(_fill(words[0].value))
    if not target or target.startswith("-") or _ANY in target or _GLOB_CHARS.search(target) or "{" in target:
        return None
    return posixpath.normpath(posixpath.join(here, target)) if here else target


def _redirect_ok(tok: _Op, target: str, table, here: str) -> bool:
    """The redirects a reader may carry: output or errors to /dev/null, errors onto the output and the output onto the
    errors, a file read as input, and its output written to a new file that names no place (an absolute path)."""
    if target == _NULL and ((tok.op in (">", ">>") and tok.fd in ("", "1", "2")) or tok.op in ("&>", "&>>")):
        return True
    if tok.op == ">&":
        return (tok.fd == "2" and target == "1") or (tok.fd in ("", "1") and target == "2")
    if tok.op == "<":
        return tok.fd in ("", "0")
    if tok.op in (">", ">>") and tok.fd in ("", "1") and table is not None:
        path = os.path.expanduser(_fill(target))
        return (path.startswith("/") and not path.startswith(("/dev/", "/proc/")) and _ANY not in path
                and not _GLOB_CHARS.search(path) and "{" not in path and not named(path, table, here))
    return False


def _brace_ok(bare: str) -> bool:
    """A word whose braces are lists of plain items, at most 16 words in all, and which does not start with a flag."""
    count, rest = 1, bare
    while (m := _BRACE_GROUP.search(rest)):
        items = m.group(1).split(",")
        if len(items) < 2 or not all(_BRACE_ITEM.fullmatch(item) for item in items) or (
                m.start() == 0 and any(item[:1] in ("-", "") for item in items)):
            return False                                     # a flag, or a word that may be empty, in the first place
        count *= len(items)
        rest = rest[:m.start()] + "x" + rest[m.end():]
    return count <= 16 and "{" not in rest and "}" not in rest and not rest.startswith("-")


def _cp_ok(words: list[_Word], table, here: str) -> bool:
    """`cp [-p -a -v] SRC... DEST`: copies out. Every SRC names only places a reader may read (never the keys or a
    folder holding them); DEST is an absolute path that names no place, or a folder above the Hermes root that takes
    one file whose name is no place's, with no `-a` (`cp x.txt ~/`)."""
    if table is None:
        return False
    flags: set[str] = set()
    ops: list[str] = []
    for w in words[1:]:
        v = w.value
        if v.startswith("-") and len(v) > 1:
            if not set(v[1:]) <= set("pav"):
                return False
            flags |= set(v[1:])
        else:
            ops.append(v)
    if len(ops) < 2:
        return False
    dest = os.path.expanduser(_fill(ops[-1]))
    if not dest.startswith("/") or _ANY in dest or _GLOB_CHARS.search(dest) or "{" in dest:
        return False
    if any(named(src, table, here) - table.readable for src in ops[:-1]):
        return False
    if not named(dest, table, here):
        return True
    base = posixpath.basename(ops[0].rstrip("/")).lower()
    return len(ops) == 2 and "a" not in flags and table.far_only(dest) and base not in table.name_words()


def simple_reader(text: str, table=None, cwd_hint: str = "", only=None) -> bool:
    """True only when the WHOLE call is a sequence (`;`, `&&`, `||`, a line end) or a pipe of statements that each
    start with a command of `READERS`, written plainly, with only the flags of its row and plain words after it.
    The only redirects are to /dev/null and `2>&1`. Everything else is False: an assignment before the command, a
    path to the command, a wrapper, a substitution, a variable but the home forms, a here-document, a function or
    an alias, a PATH-like assignment anywhere, a backslash outside single quotes."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_READER:
        return False
    if _CONTROL.search(text) or _ENV_HAZARD.search(text):
        return False
    return all(_reader_reading(toks, stray, table, cwd_hint, only) for toks, stray in _readings(text))


def _reader_reading(toks: list, stray: bool, table, cwd_hint: str, only) -> bool:
    if stray or len(toks) > 1024:
        return False
    statement: list[_Word] = []
    count, i, need, ifs, ended_cd = 0, 0, False, 0, False      # need: a `|`, `&&` or `||` waits for its next statement
    here = cwd_hint                                          # the folder the next statement runs in (a `cd` moves it)
    toks.append(_Op("\n"))
    while i < len(toks):
        tok = toks[i]
        i += 1
        if isinstance(tok, _Word):
            statement.append(tok)
        elif tok.op in (";", "&&", "||", "|", "\n"):
            if statement:
                stripped = _strip_control(statement, ifs)
                if stripped is None:
                    return False
                statement, ifs = stripped
            if statement:
                count += 1
                ended_cd = False
                if count > 64:
                    return False
                if statement[0].plain and statement[0].value == "cd":
                    here = _cd_target(statement, here)       # `cd PLAINWORD`: the folder later statements run in
                    if here is None:
                        return False
                    ended_cd = True
                elif not _reader_statement(statement, table, here, only):
                    return False
                statement, need = [], tok.op in ("&&", "||", "|")
            elif tok.op != "\n":
                if not (tok.op == ";" and ifs):
                    return False                             # `| cat`, `;;`, a `;` with nothing before it
        else:
            target = toks[i] if i < len(toks) else None
            i += 1
            if not statement or not isinstance(target, _Word) or not target.plain:
                return False
            if not _redirect_ok(tok, target.value, table, here):
                return False
    if ifs:
        return False
    return count > 0 and not need and not ended_cd           # a call that ends in a `cd` leaves the shell in a new folder


# -- a tool call --------------------------------------------------------------------------------------------------------
def _dump(args: Any) -> str:
    """What is left of a call past the depth cap, as one text; a text that cannot be made counts as a name of every place."""
    try:
        return json.dumps(args, ensure_ascii=False, default=str)
    except (ValueError, RecursionError, TypeError):
        return _EVERY


def path_values(args: Any, depth: int = 0, key: str = ""):
    """(argument name, value) of every string a tool call carries, at any depth: nested maps and lists, whatever the
    argument is called (`path`, `filename`, `destination`, `source`, `paths`, `input.path`, `pattern`, a list of
    words). The name is the nearest map key. THE argument walker: the folder rule and the config rule both read it."""
    if isinstance(args, str):
        yield key, args
    elif depth > MAX_ARG_DEPTH:
        yield DEEP, _dump(args)                              # past the cap: the rest as one text, judged coarsely
    elif isinstance(args, dict):
        for k, v in args.items():
            yield from path_values(v, depth + 1, str(k))
    elif isinstance(args, (list, tuple)):
        for v in args:
            yield from path_values(v, depth + 1, key)


def paths_of(args: dict, extra=()) -> list[str]:
    """The path arguments of a file tool: every short one-line value that is neither a command, code, a working
    folder nor a content (`CONTENT_KEYS`), then `extra` (the paths of a patch's headers)."""
    out = []
    for key, value in path_values(args):
        if key in SHELL_KEYS or key in CODE_KEYS or key in CWD_KEYS or key in CONTENT_KEYS:
            continue
        value = value.strip()
        if value and len(value) <= 4096 and "\n" not in value:
            out.append(value)
        if len(out) >= MAX_VALUES:
            break
    return [*out, *extra]


def _command_texts(value: Any):
    """A command argument's texts: a string, or a list of words (`cmd: ["rm", "x"]`) as the one line it runs as."""
    if isinstance(value, (list, tuple)) and value and all(isinstance(v, str) for v in value):
        yield " ".join(shlex.quote(v) for v in value)
    else:
        for _, text in path_values(value):
            yield text


def _walk(args: Any, depth: int = 0, key: str = ""):
    """("shell" | "code" | "value", argument name, text) of everything a tool call carries, at any depth: a command
    and code are found under their names wherever they sit (`{"input": {"command": ...}}`); the folder a call runs
    in is not a value."""
    if isinstance(args, str):
        yield "value", key, args
    elif depth > MAX_ARG_DEPTH:
        yield "deep", DEEP, _dump(args)
    elif isinstance(args, dict):
        for k, v in args.items():
            k = str(k)
            if k in SHELL_KEYS or k in CODE_KEYS:
                for text in _command_texts(v):
                    yield ("shell" if k in SHELL_KEYS else "code"), k, text
            elif k not in CWD_KEYS:
                yield from _walk(v, depth + 1, k)
    elif isinstance(args, (list, tuple)):
        for v in args:
            yield from _walk(v, depth + 1, key)


#: Words that start a command line, besides the readers: what a tool argument must begin with to be read as a shell line.
_COMMANDS = frozenset(("rm mv cp ln touch mkdir rmdir chmod chown chgrp dd tee truncate shred unlink install patch rsync scp "
                       "curl wget git tar zip unzip gzip gunzip bzip2 xz make su" "do doas env nohup xargs exec command "
                       "builtin source eval cd pushd popd export unset set rclone sqlite3 vi vim nano ed ex emacs "
                       "pip pip3 npm npx yarn uv hermes").split()) | frozenset(READERS) | _INTERPRETERS


def looks_shell(value: str) -> bool:
    """A tool argument that reads as a shell command line: it holds a blank or a shell separator, and its first word (past
    assignments and control words) is a known command or a path (review S-3)."""
    text = value.strip()
    if not text or len(text) > MAX_TEXT or not _RESCAN.search(text):
        return False
    toks, _ = _lex(text[:4096])
    for tok in toks:
        if isinstance(tok, _Op):
            continue
        if _ASSIGNMENT.match(tok.value) or tok.value in _KEEPS_START:
            continue
        base = _VERSIONED.sub("", tok.value.rsplit("/", 1)[-1].lower())
        return base in _COMMANDS or tok.value[:1] in "/.~" or "/" in tok.value
    return False


def _value_names(scan: _Scan, value: str, whole_only: bool) -> None:
    """A tool argument's value as ONE path (a space in it is part of the path), and, for an argument that is no
    content, the nets over its text."""
    value = value.replace("\0", " ")
    text = value.strip()
    if text and len(text) <= 4096 and "\n" not in text:
        for each in _variants(text):
            scan.word(each)
    elif not whole_only and len(value) > MAX_TEXT:
        scan.hits |= _coarse(value, scan.table, scan.hint)
        return
    if not whole_only:
        scan.nets(value)


_PROSE_SPLIT = re.compile(r"[()<>\[\]{}\"'\x60?!,;=|&]+")


def _prose_words(token: str) -> list[str]:
    """The path-like words of one blank-free prose token: the token with a sentence's punctuation off its edges, and each
    piece of it between markdown and URL punctuation (`![x](K/identity.key)`, `?K/identity.key`, `<K/x>`, `(K/x)`, `"K/x"`)
    that holds a slash or starts a home (Hermes finds a bare path after any character that is no `/`, `:`, `.` or word
    character, `gateway/platforms/base.py`)."""
    out = [token.lstrip(_PROSE_EDGE).rstrip(_PROSE_EDGE + ".!?")]
    if _PROSE_SPLIT.search(token):
        for piece in _PROSE_SPLIT.split(token)[:64]:
            piece = piece.lstrip(_PROSE_EDGE).rstrip(_PROSE_EDGE + ".!?")
            if piece and ("/" in piece or piece.startswith("~")) and piece not in out:
                out.append(piece)
    return out


def _prose_names(scan: _Scan, value: str, prose: _Scan) -> None:
    """A text tool's prose (`TEXT_TOOLS`). A `MEDIA:` tag in it is a file sent, whatever its case or spacing: its path (and
    the few tokens after it, joined: an unquoted path may hold blanks) is judged like any path, every place. A word of the
    prose that holds a slash is judged against the keys alone, whether or not it follows a tag (Hermes also delivers a bare
    local path found in a reply): `prose` collects those, and what it names that a reader may read is left free."""
    text = value[:MAX_TEXT]
    for tags, m in enumerate(_MEDIA.finditer(text)):
        if tags >= MAX_MEDIA_TAGS:
            scan.hits |= _coarse(text[m.start():], scan.table, scan.hint)
            break
        path = m.group(1)
        _value_names(scan, path[1:-1] if path[:1] in _MEDIA_QUOTES and path[-1:] == path[:1] and len(path) > 1 else path, True)
        tail = text[m.start() + len("MEDIA:"):m.start() + len("MEDIA:") + 512].split("\n")[0].split("MEDIA:")[0].split()
        for upto in range(2, min(len(tail), MEDIA_SPACED) + 1):
            _value_names(scan, " ".join(tail[:upto]).strip(_MEDIA_QUOTES), True)
    seen = 0
    for each in text.split():
        if "/" in each or each.startswith("~"):
            for word in _prose_words(each):
                seen += 1
                if seen > MAX_WORDS:
                    prose.hits |= _coarse(text, prose.table, "")
                    return
                if word.upper().startswith("MEDIA:"):
                    word = word[6:].lstrip().strip(_PROSE_EDGE)
                if word:
                    prose.word(word)
    if len(value) > MAX_TEXT:
        prose.hits |= _coarse(value, prose.table, "")


def judge(tool_name: str, args: dict, cwd_hint: str, table: Places, editors=frozenset(), readers=READ_TOOLS,
          extra_paths=()) -> frozenset[str]:
    """The places this call is refused for (empty: the rule has nothing to say).

    * a command (`command`, `cmd`, `argv`) that names a place and is not a simple reader: every place it names;
      a simple reader: only the places nothing reads (the keys);
    * code (`code`, `script`) that names a place: every place it names (code is never a simple reader);
    * any other argument, by the tool: a reader (`readers`, exact names) is refused only the places nothing reads;
      an editor (`editors`) is judged by its path arguments, its contents left alone; any other tool by every
      argument (a content only when the whole of it is one path)."""
    refuse: set[str] = set()
    keep_reading = table.readable
    scan = _Scan(table, cwd_hint)
    scan.hits = set()                                        # a file tool does not run in the call's folder
    is_editor = tool_name in editors
    seen = 0
    prose = _Scan(table, "")
    prose.hits = set()
    for kind, key, value in _walk(args):
        seen += 1
        if seen > MAX_VALUES:
            scan.hits |= _coarse(value, table, scan.hint)
        elif kind == "shell":
            found = named(value, table, cwd_hint)
            if found:
                reader = simple_reader(value, table, cwd_hint)
                found = settle(found, reader and simple_reader(value, table, cwd_hint, True))
                refuse |= found if not reader else found - keep_reading
        elif kind == "deep":
            scan.hits |= set(table.names) if value == _EVERY else _coarse(value, table, scan.hint)
        elif kind == "code":
            refuse |= named(value, table, cwd_hint, code=True)
        elif tool_name in TEXT_TOOLS and re.search(r"\s", value.strip()):
            _prose_names(scan, value, prose)
        elif not (is_editor and key in CONTENT_KEYS):
            if tool_name not in readers and looks_shell(value):      # a command line under any argument name
                found = named(value, table, cwd_hint)
                refuse |= settle(found, simple_reader(value, table, cwd_hint, True))
            _value_names(scan, value, key in CONTENT_KEYS)
    for path in extra_paths:
        _value_names(scan, path, True)
    refuse |= (prose.hits & set(table.names)) - keep_reading   # a path in prose: judged against the keys only (a folder that holds them is no mention)
    hits = settle(scan.hits, tool_name in NAMES_ONLY_TOOLS or (tool_name == "search_files" and args.get("target") == "files"))
    refuse |= hits - keep_reading if tool_name in readers else hits
    return frozenset(refuse)
