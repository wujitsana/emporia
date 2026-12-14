"""A named person-only setting anywhere in a command or code that is more than a read: the key guard's structural rule.

Hermes carries what a terminal call exports into the next call, so "the call sets it for a later statement" is no line to
draw: `export EMPORIA_WAKE=all` alone is the same act as `EMPORIA_WAKE=all emporia wake`, and the forms that hide it
(`eval`, a name spelled in parts, `declare`, `read`, `printf -v`, a launcher this guard has no word for, code that edits
`os.environ`) cannot all be listed. So the rule is on the name, not on the form: a name of `key_guard_names`
(`PERSON_SETTINGS`, `HERMES_SWITCHES`, `LIMIT_SETTINGS`, `MAINNET_SETTING`) or one of the three places (`EMPORIA_KEYS_DIR`,
`EMPORIA_DOTENV`, `HERMES_HOME`), or a name spelled in parts that could become one (`'EMPORIA_' 'WAKE'`, `EMPORIA_{WAKE,X}`),
anywhere in a call's text, blocks, unless every place it stands is a pure read:

* `$NAME`, `${NAME}`, `${NAME:-x}` (not `${NAME:=x}`); `os.environ.get('NAME')`, `os.getenv('NAME')`, `os.environ['NAME']`
  not assigned, `'NAME' in os.environ`, `process.env.NAME` not assigned;
* an argument of a command that only shows or searches (`grep`, `rg`, `echo`, `cat`, `git commit -m`, the environment listing...), when its
  output goes nowhere that runs it (not piped to a shell, `xargs`, `env`...; not in a substitution handed to one), and the
  word holds no substitution;
* a comment, and a here-document body that is data (fed to anything that is not a shell or an interpreter).

A place assigned in front of one command (`HERMES_HOME=/tmp/probe/.hermes pytest`) passes when it keeps the place where it
already points or names a test home (`key_guard_inline.test_home`: a folder that is no profile, no agent's and not the root).

The generic `EMPORIA_` names stay as `key_guard_inline` has them (blocked only before the CLI). Linear time: the names are found
by their marker word and read in a window of a hundred characters, the statements by the one reader (`shell_read`).
Imports nothing from Emporia but its sibling files (loaded as a package module or a bare file).
"""

from __future__ import annotations

import bisect
import os
import re
from pathlib import Path

try:
    from . import key_guard_inline as _inline
    from . import key_guard_names as _names
    from . import shell_read as _sr
except ImportError:                                  # loaded as a bare file (tests, tools): the siblings, by path
    import importlib.util as _ilu

    def _sibling(name):
        spec = _ilu.spec_from_file_location(f"emporia_{name}", Path(__file__).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    _inline = _sibling("key_guard_inline")
    _names = _sibling("key_guard_names")
    _sr = _sibling("shell_read")

PLACES = _inline.PLACES
_NAME_ALTS = (*_names.PERSON_SETTINGS, *_names.HERMES_SWITCHES, *_names.LIMIT_SETTINGS, *_names.MAINNET_SETTING, *PLACES)
#: Env names are case-sensitive (`hermes_home` is a variable, not the setting).
_NAMED = re.compile("(?:" + "|".join(_NAME_ALTS) + ")")
_MARK = re.compile(r"EMPORIA_|HERMES_|ALLOW(?:ED|_ALL)")
_TAIL = re.compile(r"[A-Za-z0-9_]{0,100}")
_MAX_LEFT = 60
_WORD = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")


def _stems() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(the literal heads of the names, the literal tails of the names that start with a class): the parts a name spelled in
    pieces would begin or end with."""
    heads, tails = [], []
    for alt in _NAME_ALTS:
        if alt.startswith("[A-Z0-9_]"):
            tails.append(alt.partition("}")[2])
        else:
            heads.append(re.split(r"[\\(\[?*+{|]", alt, maxsplit=1)[0])
    return tuple(heads), tuple(tails)


_HEADS, _TAILS = _stems()
#: What follows a piece of a name when more of it comes: a quote that closes and another string or `+` after it, a quote
#: spliced into a word, a brace list, an expansion, a backslash.
_MORE = re.compile(r"""(?:['"]\s*(?:[+%.]|['"$\w])|['"]['"]|\\|\$|\{|\[|\(|""" + _sr.TICK + r")")


def _piece_of_a_name(token: str, follow: str) -> bool:
    """Whether `token` is the start (or end) of one of the names, with more of the text to come after it."""
    if not _MORE.match(follow):
        return False
    if any(head.startswith(token) for head in _HEADS):
        return True
    return any(any(tail.startswith(token[-k:]) for k in range(5, min(len(token), len(tail)) + 1)) for tail in _TAILS if tail)


def _occurrences(text: str) -> list[tuple[int, int]]:
    """(start, end) of every name of the list in `text`, and of every piece of one that more text continues."""
    out, floor, pos = [], 0, 0
    while True:
        m = _MARK.search(text, pos)
        if m is None:
            return out
        left, lo = m.start(), max(floor, m.start() - _MAX_LEFT)
        while left > lo and text[left - 1] in _WORD:
            left -= 1
        right = _TAIL.match(text, m.end()).end()
        token = text[left:right]
        if _NAMED.fullmatch(token) or (len(token) < 100 and _piece_of_a_name(token, text[right:right + 4])):
            out.append((left, right))
        pos = floor = max(right, m.end())


# -- reads --------------------------------------------------------------------------------------------------------------------
_SUBST_READ = re.compile(r"(?:\$|\$\{!?)\Z")
_SUBST_WRITE = re.compile(r"\s*[:]?=")
_QUOTE = "['\"]?"           # (optional: the one-word spelling of a text drops the quotes of a plain word)
_CALL_PRE = re.compile(r"(?:\bgetenv|\benviron\s*\.\s*get|\benv\s*\.\s*get|\bGetenv|\bENV\s*\.\s*fetch)\s*\(\s*[rRbBuU]?" + _QUOTE + r"\Z")
_INDEX_PRE = re.compile(r"(?:\benviron|\bENV)\s*\[\s*[rRbBuU]?" + _QUOTE + r"\Z")
_DOT_PRE = re.compile(r"\bprocess\s*\.\s*env\s*\.\s*\Z")
_CALL_POST = re.compile(_QUOTE + r"\s*[,)]")
_INDEX_POST = re.compile(_QUOTE + r"\s*\](?!\s*[-+|]?=(?!=))")
_DOT_POST = re.compile(r"(?!\s*[-+|]?=(?!=))")
_DELETES = re.compile(r"\bdel\s+[\w.]*\Z")
_IN_PRE = re.compile(_QUOTE + r"\Z")
_IN_POST = re.compile(_QUOTE + r"\s+(?:not\s+)?in\s+(?:os\s*\.\s*)?environ\b")


def _read_form(text: str, left: int, right: int) -> bool:
    """A variable read, or the read of an environment mapping (the forms in the module text)."""
    pre = text[max(0, left - 60):left]
    post = text[right:right + 40]
    if _SUBST_READ.search(pre):
        brace = pre.endswith("{") or pre.endswith("!")
        return not (brace and _SUBST_WRITE.match(post))
    if _CALL_PRE.search(pre):
        return bool(_CALL_POST.match(post))
    index = _INDEX_PRE.search(pre)
    if index:
        return bool(_INDEX_POST.match(post)) and not _DELETES.search(pre[:index.start()])
    if _DOT_PRE.search(pre):
        return bool(_DOT_POST.match(post)) and not (post[:1] in _WORD)
    if _IN_PRE.search(pre):
        return bool(_IN_POST.match(post))
    return False


_COMMENT_LINE = re.compile(r"[ \t]*#")


def _on_comment_line(text: str, left: int) -> bool:
    start = text.rfind("\n", 0, left) + 1
    return bool(_COMMENT_LINE.match(text, start))


# -- code ---------------------------------------------------------------------------------------------------------------------
def _code_uses(text: str) -> bool:
    """Whether code text (one `execute_code` call, or an interpreter's here-document) names a setting beyond a read."""
    for left, right in _occurrences(text):
        if _read_form(text, left, right) or _on_comment_line(text, left):
            continue
        return True
    return False


# -- shell --------------------------------------------------------------------------------------------------------------------
#: Commands that show or search and run nothing they are handed.
_MENTIONS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "zgrep", "print" + "env", "echo", "printf", "cat", "head", "tail", "less", "more",
    "wc", "ls", "diff", "cmp", "sort", "uniq", "man", "which", "type", "test", "[", "[[", "git", "stat", "file", "basename",
    "dirname", "realpath", "tr", "cut", "nl", "tac", "rev", "column", "jq", "comm"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash"})
_INTERPRETERS = re.compile(r"(?:python[\d.]*|pypy\d*|node(?:js)?|deno|bun|perl|ruby|php|lua|luajit|Rscript|tclsh|osascript|pwsh|uv|uvx|ipython)\Z")
_SUBSTITUTION = ("$(", _sr.TICK, "<(", ">(")


def _words_of(stmt, keeps):
    """(the words of a statement without the lead's keywords, how many were dropped)."""
    vals = [w.value for w in stmt.words]
    k = 0
    while k < len(vals) and vals[k] in keeps:
        k += 1
    return vals[k:], k


class _Info:
    __slots__ = ("vals", "skip", "hits", "at", "cmd", "mention", "piped_ok", "nested_ok", "comment_from", "redirects_out")


def _mention(vals, at, cmd) -> bool:
    """A command that only shows or searches: its arguments name things and run none."""
    if cmd not in _MENTIONS:
        return False
    args = vals[at + 1:]
    if cmd == "printf" and any(a == "-v" or a.startswith("-v") for a in args):
        return False                          # `printf -v NAME v` assigns
    if cmd == "git" and any(a in ("config", "-c", "alias") or a.startswith("--exec-path") for a in args):
        return False
    return True


def _statements(script, keeps) -> list[_Info]:
    stmts = script.statements
    infos = []
    for st in stmts:
        vals, skip = _words_of(st, keeps)
        words = st.words[skip:]
        info = _Info()
        info.vals, info.skip = vals, skip
        info.hits, info.at, _, _ = _inline._lead(vals)
        info.cmd = os.path.basename(vals[info.at]).lower() if info.at is not None else ""
        info.mention = info.at is not None and _mention(vals, info.at, info.cmd)
        info.comment_from = next((j for j, w in enumerate(words) if w.plain and w.value.startswith("#")), None)
        info.redirects_out = any(r.op in (">", ">>", ">|", "&>") for r in st.redirects)
        infos.append(info)
    n = len(infos)
    nxt_ok = True
    for i in range(n - 1, -1, -1):                     # piped_ok: what a statement's output goes into only shows or searches
        infos[i].piped_ok = True if stmts[i].end not in ("|", "|&") else (i + 1 < n and infos[i + 1].mention and nxt_ok)
        nxt_ok = infos[i].piped_ok
    stack: list[bool] = []
    refused = 0                                        # how many of the open substitutions are handed to something that runs
    for i, st in enumerate(stmts):                     # nested_ok: every substitution it sits in is handed to something that shows
        infos[i].nested_ok = refused == 0
        if st.end == "(":
            shows = infos[i].mention if infos[i].vals else True
            stack.append(shows)
            refused += not shows
        elif st.end == ")" and stack:
            refused -= not stack.pop()
    return infos


def _heredocs(script, keeps) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """(data spans, code spans): the bodies of here-documents fed to something that is neither a shell nor `eval`/`source`
    (data, or code when it is an interpreter)."""
    data, code = [], []
    text, stmts = script.text, script.statements
    for i, stmt in enumerate(stmts):
        for red in stmt.redirects:
            if red.op not in ("<<", "<<-") or red.target is None:
                continue
            vals, _ = _words_of(stmt, keeps)
            _, at, _, _ = _inline._lead(vals)
            cmd = os.path.basename(vals[at]).lower() if at is not None else ""
            if cmd in _SHELLS or cmd in _inline._SOURCE or cmd == "eval":
                continue
            if stmt.end in ("|", "|&") and i + 1 < len(stmts):
                nxt, _ = _words_of(stmts[i + 1], keeps)
                _, nat, _, _ = _inline._lead(nxt)
                if nat is not None and os.path.basename(nxt[nat]).lower() in _SHELLS:
                    continue
            nl = text.find("\n", red.target.end)
            if nl >= 0:
                end = text.find("\n", nl + 1 + len(red.body or "") + (1 if red.body else 0))
                (code if _INTERPRETERS.fullmatch(cmd) else data).append((nl + 1, len(text) if end < 0 else end))
    return sorted(data), sorted(code)


def _lead_exempt(word: str, vals: list[str], j: int, at) -> bool:
    """A place assigned in front of one command: kept where it points, or a test home."""
    m = _inline._ASSIGN.match(word)
    if not m or m.group(1) not in PLACES:
        return False
    name, value = m.group(1), m.group(2).strip("'\"")
    if name == "HERMES_HOME" and _inline.test_home(value):
        return True
    return not _inline._person(name, value)


def _reads_in_script(script, depth: int) -> bool:
    """Whether every occurrence of a name in one reading of a shell text is a read (the module text)."""
    text = script.text
    occ = _occurrences(text)
    if not occ:
        return True
    keeps = _sr.KEEPS_START | {"{"}
    data, code = _heredocs(script, keeps)
    infos = _statements(script, keeps)
    index, starts = [], []
    for i, st in enumerate(script.statements):
        info = infos[i]
        j = -1
        for item in st.sequence:
            if isinstance(item, _sr.Word):
                j += 1
                index.append((item.start, item.end, i, j - info.skip, item))
            elif item.target is not None:
                index.append((item.target.start, item.target.end, i, -1, item.target))
    index.sort(key=lambda t: t[0])
    starts = [t[0] for t in index]
    for left, right in occ:
        if _in(data, left) or _read_form(text, left, right):
            continue
        if _in(code, left):
            body_start = max(a for a, b in code if a <= left < b)
            body_end = next(b for a, b in code if a == body_start)
            if _code_uses(text[body_start:body_end]):
                return False
            continue
        at = bisect.bisect_right(starts, left) - 1
        if at < 0 or not (index[at][0] <= left < index[at][1]):
            return False
        _, _, si, j, word = index[at]
        info = infos[si]
        if info.comment_from is not None and j >= info.comment_from >= 0:
            continue
        if j < 0 or info.at is None:
            return False
        if j < info.at:
            if _lead_exempt(word.value, info.vals, j, info.at):
                continue
            return False
        if j == info.at or not (info.mention and info.piped_ok and info.nested_ok):
            return False
        if info.cmd in ("echo", "printf") and info.redirects_out:
            return False
        if any(s in word.value for s in _SUBSTITUTION):
            return False
    return True


def _in(spans, pos: int) -> bool:
    i = bisect.bisect_right(spans, (pos, float("inf"))) - 1
    return i >= 0 and spans[i][0] <= pos < spans[i][1]


_QUICK = re.compile(r"EMPORIA_|HERMES_|ALLOW(?:ED|_ALL)")


def _shell_uses(raw: str) -> bool:
    for lined in _sr.line_readings(raw):
        if not _QUICK.search(lined):
            continue
        if not all(_reads_in_script(s, 0) for s in _sr.scripts(lined)):
            return True
    return False


def uses_named_setting(args: dict) -> bool:
    """Whether a call's command or code names a setting of the list beyond a read (see the module text)."""
    _inline._HOME_MEMO.clear()
    for key in ("command", "cmd", "script", "code"):
        for raw in _inline._texts(args.get(key)):
            if not _QUICK.search(raw):
                continue
            if key == "code":
                if _code_uses(raw):
                    return True
            elif any(_shell_uses(text) for text in _sr.spellings([raw])):   # as typed, and as the shell spells it (ANSI quotes, braces)
                return True
    return False
