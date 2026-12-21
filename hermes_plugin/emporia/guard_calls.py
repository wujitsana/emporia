"""The resolver of the key guard (design section 1.4): a text becomes a flat list of calls.

read(text, ...) parses a shell text (shell_ast), walks the tree once with a threaded scope and gives, for every command
that runs, a Call: the program (through wrappers, paths, runner strings and substitutions), its argv after quote removal
as shell_words.Values, its environment, its redirects, the context it runs in and where the line stands. Nothing is
judged here: rules are tables over the calls (guard_rules).

What the walk does, in one pass:

* a prefix assignment goes to the call's env; a bare assignment at the top of the text gives a local constant
  (A=rounds; emporia $A on is the call emporia rounds on); a for variable over spelled words is finite inside the body;
* the command word is spelled, finite, found by a locator (command -v X), or unknown; its name is the basename, folded
  (case and NFKC) so /usr/local/bin/EMPORIA is emporia;
* a name the text defines as a function or an alias is an unknown program (an alias with a spelled value is replaced by it);
* wrappers (guard_programs.WRAPPERS) are skipped for their inner command; shells, eval, su -c, ssh, watch, trap,
  git runner options, find -exec and xargs give nested texts that are read again (charged to the call's budget);
* a program with no row, or a row whose options are not all listed, is *unknown*: every suffix of its argv that starts with a
  protected program name is a call of its own, and every word is scanned for protected names (the embedded scan).

Bounds are counts (design section 3). A bound that is reached is a flag on the reading (Reading.flags); the caller answers
the unread ask. Self-contained apart from its siblings (package module or bare file).
"""

from __future__ import annotations

import copy as _copy
import os
import re as _re
import unicodedata
from typing import NamedTuple

try:
    from . import guard_paths as gpaths
    from . import guard_programs as gp
    from . import py_read
    from . import shell_ast as sa
    from . import shell_words as sw
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbors, by path
    import importlib.util as _ilu
    import sys as _sys
    from pathlib import Path as _Path

    def _sibling(name: str):
        mod = _sys.modules.get("emporia_guard_" + name)
        if mod is None:
            spec = _ilu.spec_from_file_location("emporia_guard_" + name, _Path(__file__).with_name(name + ".py"))
            mod = _ilu.module_from_spec(spec)
            _sys.modules["emporia_guard_" + name] = mod
            spec.loader.exec_module(mod)
        return mod
    sa, sw, gp, py_read = _sibling("shell_ast"), _sibling("shell_words"), _sibling("guard_programs"), _sibling("py_read")
    gpaths = _sibling("guard_paths")

MAX_CALLS = 8_192                 # calls of one tool call
MAX_CANDIDATES = 256              # embedded-scan candidates of one call
MAX_CANDIDATE_WORDS = 64          # words read after a candidate
MAX_LOCAL_NAMES = 64              # local constants
MAX_LOCAL_VALUES = 8              # values of one constant
MAX_LOOP_VALUES = 64              # values of a for list (each is read; a list past it leaves the variable unknown)
MAX_ALIAS_DEPTH = 4
MAX_WRAP_DEPTH = 16               # wrappers inside wrappers
MAX_VARIANTS = 256                # argv variants of one call
MAX_CWD = 16                      # cd chain
QUOTE_LOOK = 512                  # how far a quote is looked at for its closing mate
RUN, LIVE = "run", "live"
CRON_PROGRAM = "cron" + "tab"                  # spelled from parts: the install scan reads the word in a source file
#: Builtins and lookups that run nothing: their words are names and values, not command lines.
BUILTINS = frozenset(("cd pushd popd export declare typeset local readonly unset alias unalias read set shopt exit return break "
                      "continue wait : which type whereis hash enable umask ulimit getopts mapfile readarray let shift").split())
_NAME_END = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
_CUT = ";|&\n" + sa.TICK
_GIT_RUN_KEYS = (".pager", ".editor", ".sshcommand", ".fsmonitor", ".helper", ".external", ".textconv", ".driver", ".clean",
                 ".smudge", ".process", ".cmd", ".command", ".program", ".askpass", ".extcmd", ".hookspath")
_GIT_ENV_STRINGS = frozenset(("GIT_PAGER", "GIT_EDITOR", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF", "GIT_ASKPASS", "GIT_SEQUENCE_EDITOR",
                              "GIT_SSH", "PAGER", "EDITOR", "VISUAL", "PROMPT_COMMAND", "BASH_ENV", "ENV", "LESSOPEN", "LESSCLOSE",
                              "MANPAGER", "SHELL", "BROWSER", "PS0", "PS1", "PS2", "PS4", "GH_PAGER", "GH_EDITOR", "SSH_ASKPASS",
                              "SUDO_ASKPASS", "SUDO_EDITOR", "FCEDIT"))
_GIT_RUNNER_SUBS = {"bisect": ("run",), "submodule": ("foreach",), "rebase": ()}



#: find's tests whose value is a pattern for the files it picks: a whole path (* crosses a slash), a name, a regular expression.
_FIND_PATH_TESTS = frozenset(("-path", "-ipath", "-wholename", "-iwholename"))
_FIND_NAME_TESTS = frozenset(("-name", "-iname", "-lname", "-ilname"))
_FIND_REGEX_TESTS = frozenset(("-regex", "-iregex"))
_FIND_MAX_FOUND = 16


def _found_files(head, folder: str = "") -> sw.Value:
    """The files a find hands its -exec command as {}: one pattern per start point and test, with an unknown piece (that
    crosses a slash, as find's * does) where find matches anything. 'find / -path '*/keys/*' -exec cat {} +' reads files
    named like /x/keys/y, so the command after -exec is judged on that, not on a word nothing is known of. folder: the known
    working folder, where a relative start point is (cd <home>; find . -exec cat {} +)."""
    texts = [v.texts[0] if v.known and v.texts else None for v in head]
    starts: list[str] = []
    for text in texts[1:]:
        if text is not None and (text.startswith("-") or text in ("(", "!", ")")):
            break
        starts.append(text.rstrip("/") if text else sw.WILD)
    starts = starts or ["."]
    if folder:
        starts = [_in_folder(folder, s) for s in starts]
    star = lambda s: s.replace("*", sw.WILD)
    pats: list[str] = []
    for i, text in enumerate(texts[:-1]):
        value = head[i + 1]
        for given in tuple(value.texts) + tuple(value.patterns):
            if text in _FIND_PATH_TESTS:
                pats.append(star(given))
            elif text in _FIND_NAME_TESTS:
                pats += [p for s in starts for p in (s + "/" + star(given), s + "/" + sw.WILD + "/" + star(given))]   # the name at any depth, the start folder too
            elif text in _FIND_REGEX_TESTS:
                pats.append(given.replace(".*", sw.WILD).replace(".+", sw.WILD))
    if not pats:
        pats = [s + "/" + sw.WILD for s in starts]
    return sw.unspelled(*list(dict.fromkeys(pats))[:_FIND_MAX_FOUND])


def _in_folder(folder: str, start: str) -> str:
    """A find start point read in a known folder: . is the folder, ./x and x are under it; an absolute, ~ or unknown start is kept."""
    if not start or start.startswith(("/", "~")) or start.startswith(sw.WILD):
        return start
    while start.startswith("./"):
        start = start[2:]
    return folder.rstrip("/") if start in ("", ".") else folder.rstrip("/") + "/" + start


def _known_folder(cwd: tuple) -> str | None:
    """The absolute folder a cd chain ends in; "" when there is none or it is relative to a folder not known; None when a step is
    not known (cd $X, cd -: it may be the Hermes home, as guard_paths reads it)."""
    folder = ""
    for c in cwd:
        text = c if isinstance(c, str) else (c.texts[0] if getattr(c, "known", False) and getattr(c, "texts", None) else "")
        if not text:
            return None
        folder = text if text.startswith("/") else (folder.rstrip("/") + "/" + text if folder else "")
    return folder


def _found_in(head, cwd: tuple, homes: dict | None) -> sw.Value:
    """_found_files for each folder the cd chain may end in."""
    folder = _known_folder(cwd)
    if folder is not None:
        return _found_files(head, folder)
    hermes = (homes or {}).get("HERMES_HOME") or ""
    pats = _found_files(head).patterns + (_found_files(head, hermes).patterns if hermes.startswith("/") else ())
    return sw.unspelled(*list(dict.fromkeys(pats))[:_FIND_MAX_FOUND])


def _found_samples(found: sw.Value) -> tuple:
    """A keys folder of any home a find's patterns can pick (another profile's too), as a plain path word each: the patterns
    alone are read against this agent's homes only, a sample path by its name wherever it lies."""
    return tuple(sw.spelled(s) for s in dict.fromkeys(gpaths.keys_sample(p) for p in found.patterns) if s)[:4]

class Redirect(NamedTuple):
    op: str                        # >, >>, <, <<, <<<, &>, ...
    fd: str
    target: sw.Value | None
    ptarget: sw.Value | None       # the same with the known homes (path rules)
    text: str | None               # a here-document's body or a here-string's text (WILD for what the text does not spell)


#: Where a path-like token of unparsed code ends (one character class, read in one pass).
_TOKEN_END = _re.compile(r"[\s'\"(),;=\[\]{}]+")


#: 's' and its delimiter just before a command line in a sed script (s,x,CMD,e; s/x/CMD/e): the delimiter closes the command line.
_SED_SUBST = _re.compile(r"(?:^|[\s;{}'\"])s([,/|#@:!%])[^,/|#@:!%]*\1$")


class Call:
    """One command that runs. program is the folded basename ('' when unknown); kind the table's reading of it:
    "data", "reader", "wrapper", "shell", "python", "git", "plain" (a known program with no row of relief) or "unknown";
    argv the words after the program; pargv the same resolved with the known homes; origin how the call was found
    ("text", "runner", "substitution", "suffix", "embedded", "python", "stdin"); via the wrappers passed through."""
    __slots__ = ("program", "kind", "argv", "pargv", "env", "redirs", "context", "origin", "depth", "shown", "cwd", "via", "data",
                 "flags", "attrs", "fed", "pattern", "head")

    def __init__(self, program: str, kind: str, argv: tuple, pargv: tuple, env: dict, redirs: tuple, context: str, origin: str,
                 depth: int, shown: str, cwd: tuple, via: tuple = ()) -> None:
        self.program, self.kind, self.argv, self.pargv, self.env, self.redirs = program, kind, argv, pargv, env, redirs
        self.context, self.origin, self.depth, self.shown, self.cwd, self.via = context, origin, depth, shown, cwd, via
        self.data = kind == "data"
        self.flags: set[str] = set()
        self.attrs: dict = {}
        self.fed = False                     # standard input fed words that are in no argv (xargs)
        self.pattern = ""                    # an unknown command word's pattern
        self.head = None                     # the command word of the statement, as a path word (a script or a program given by its path)

    def __repr__(self) -> str:
        return f"Call({self.program or self.pattern!r}, {self.kind}, {[v.texts or v.patterns for v in self.argv]}, {self.origin})"

    def variants(self, cap: int = MAX_VARIANTS) -> list[list[str | None]]:
        """Every argv this call can be: each known word's strings (a product, at most cap); an unspelled word is None."""
        return variants(self.argv, cap)


def picks(options, cap: int) -> list[list] | None:
    """Every way to take one of each word's options, as lists of words in order; None when they are more than cap. A word
    with one option is added to the lists that are there (a new list for each word made a long command line cost its
    length squared), and each step is counted against the call's work bound."""
    out: list[list] = [[]]
    for choice in options:
        sw.spend(len(out))
        if len(choice) == 1:
            for row in out:
                row.append(choice[0])
            continue
        out = [row + [o] for row in out for o in choice]
        if len(out) > cap:
            return None
    return out


def variants(argv, cap: int = MAX_VARIANTS) -> list[list[str | None]]:
    out = picks((list(v.texts) if v.known else [None] for v in argv), cap)
    return out if out is not None else [[x.text if x.spelled else None for x in argv]]


class Reading:
    """The calls of one text and the flags of what could not be read (guard.unread)."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.flags: set[str] = set()
        self.texts = 0
        self.python: list = []                # py_read.PyRead of each Python text read (its facts are the other rules' input)


class Consts(dict):
    """The local constants of a scope: name -> the strings an assignment gave it. A value with a string longer than
    sw.MAX_VALUE is not kept (the name is then unknown, as one nothing assigned: A=$A$A said over and over doubles a string
    until it fills the memory). Every assignment of the walk goes through here, so no way of writing one is left out."""
    __slots__ = ("flags",)

    def __init__(self, source=(), flags: set | None = None) -> None:
        dict.__init__(self, source)
        self.flags = flags if flags is not None else getattr(source, "flags", None) if isinstance(source, Consts) else set()

    def over(self) -> None:
        """A value past a bound was left out: the reading is not whole (the flag the unread ask reads; shell_words calls this too)."""
        self.flags.add("value")

    def __setitem__(self, name, texts) -> None:
        if sw.kept(texts):
            dict.__setitem__(self, name, texts)
        else:
            self.pop(name, None)
            self.over()


class Scope:
    """What the walk knows at one point: local constants, the working folder chain, defined names. Copied for a subshell."""
    __slots__ = ("consts", "cwd", "funcs", "aliases", "exported", "feed", "bodies", "positional", "arrays")

    def __init__(self) -> None:
        self.consts: Consts = Consts()
        self.cwd: list[sw.Value] = []
        self.funcs: set[str] = set()
        self.aliases: dict[str, str] = {}
        self.exported: set[str] = set()
        self.feed: str | None = None                  # the text a pipe hands the compound command being walked ('ls P | while read f')
        self.bodies: dict[str, tuple] = {}            # a function's body, read again where it is called with its words
        self.positional: tuple[str, ...] | None = None    # $@ when the text spells it (set -- a b; a function's call words)
        self.arrays: dict[str, tuple[str, ...]] = {}  # a=(x y z) with every item spelled: "${a[@]}" is those words

    def enter(self, folder: sw.Value | None) -> None:
        """A cd: the folder joins the chain. None is a folder nobody can name; one after another is still one (every reader of
        the chain reads two in a row as one, and a chain that grew with every cd past MAX_CWD cost each later call its length)."""
        if folder is not None:
            self.cwd.append(folder)
        elif not self.cwd or self.cwd[-1].known:
            self.cwd.append(sw.unspelled(sw.WILD))

    def place(self, words) -> None:
        """Set the positional words ($@, $1 ...): unknown when a word is not spelled, and when they are more than MAX_POSITIONAL
        or longer in all than sw.MAX_VALUE (set -- "$@" "$@" said over and over doubles them)."""
        words = tuple(words)
        if any(w is None for w in words):
            self.positional = None
        elif len(words) > MAX_POSITIONAL or sum(map(len, words)) > sw.MAX_VALUE:
            self.positional = None
            self.consts.over()
        else:
            self.positional = words
        _set_numbered(self)

    def copy(self) -> Scope:
        c = Scope()
        c.consts, c.cwd, c.funcs, c.aliases, c.exported = Consts(self.consts), list(self.cwd), set(self.funcs), dict(self.aliases), set(self.exported)
        c.feed, c.bodies, c.positional, c.arrays = self.feed, dict(self.bodies), self.positional, dict(self.arrays)
        return c


#: The folders a system program lives in: a reader named by a path elsewhere (./cat, /work/cat) is a program of the person's.
SYSTEM_BIN = frozenset(("/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin", "/opt/homebrew/bin", "/snap/bin"))


def _not_the_tool(text: str, name: str, env: dict, scope) -> str:
    """The name to run a command word as: the program's own name, or a name no row has when the word is a reader or data program
    that is not the system's ('./cat F' may be anything; so may 'cat F' after PATH is set for the command or the shell)."""
    if name not in gp.READERS and name not in gp.NAMES_ONLY:
        return name
    if "/" in text:
        if text.rsplit("/", 1)[0] not in SYSTEM_BIN:
            return "\x00" + name
    elif "PATH" in env or "PATH" in scope.consts:
        return "\x00" + name
    return name


def _split_ifs(words: list, consts: dict | None = None) -> list:
    """An unquoted $IFS or ${IFS} in a word is white space, so the shell splits the word there (emporia${IFS}wallet is two words).
    A spelled IFS (IFS=_) splits the spelled value of an unquoted variable at its characters (c=hermes_backup; $c is two words)."""
    def one(name):                                      # the one spelled value a constant holds (a tuple of texts)
        got = consts.get(name) if consts else None
        got = getattr(got, "texts", got)
        return got[0] if isinstance(got, (tuple, list)) and len(got) == 1 and isinstance(got[0], str) else None

    # the shell splits an unquoted expansion's value at IFS's characters, white space by default (red-team 12-16: x="wallet backup";
    # emporia $x was read as one word, so emporia wallet backup passed)
    seps = one("IFS") if consts and "IFS" in consts else " \t\n"
    seps = seps or ""

    def text_of(p):
        if p[0] == "S":                                 # a spelled substitution, unquoted: its printed words are fields too
            got = sw._substituted(p[1])
            return got if got and sw.WILD not in got else None
        if p[1] == "IFS":
            return None
        if not p[3]:
            return one(p[1])
        alts = sw._operate(p[1], p[3], consts or {}, {}, False) if consts else None
        return alts[0] if alts and len(alts) == 1 and sw.WILD not in alts[0] else None

    def splits(p) -> bool:
        if p[0] not in ("V", "S") or p[2]:
            return False
        if p[0] == "S":
            value = text_of(p) if seps else None
            return bool(value and any(c in value for c in seps))
        if p[1] == "IFS" and not p[3]:
            return True
        value = text_of(p) if seps else None
        return bool(value and any(c in value for c in seps))

    if not any(splits(p) for w in words for p in w.parts):
        return words
    out: list = []
    for w in words:
        current: list = []
        for part in w.parts:
            if splits(part):
                if current:
                    out.append(sa.Word(current))
                current = []
                if part[0] == "S" or part[1] != "IFS" or part[3]:
                    pieces = [x for x in _re.split("[" + _re.escape(seps) + "]", text_of(part))]
                    sw.spend(1 + FIELD_STEPS * len(pieces))    # each field is a word of its own: a value of many, written many times
                    for k, piece in enumerate(pieces):
                        if k:
                            if current:
                                out.append(sa.Word(current))
                            current = []
                        if piece:                    # the field as it is: no tilde, brace or quote reading on an expansion's result
                            current.append(("Q", piece) if not any(c in piece for c in "*?[") else ("T", piece))
            else:
                current.append(part)
        if current:
            out.append(sa.Word(current))
    return out


FIELD_STEPS = 16                  # what a word made by splitting a value costs, in steps (sw.spend): it is kept, so it is memory too
MAX_FUNCTION_DEPTH = 8            # a function's body read again where it is called, at most this deep (a function that calls itself)
MAX_FUNCTION_READS = 64           # and this many times in one text (f() { f; f; f; }; f): past it a call stays an unknown program, asked


def _with_positional(words, positional):
    """A command's words with "$@", $@, "$*" and $* as the words they stand for, when the text spells them (set --, a call of a
    function it defines); otherwise as they are (an unknown value)."""
    if positional is None:
        return words
    out = []
    for w in words:
        parts = getattr(w, "parts", None)
        if parts and len(parts) == 1 and parts[0][0] == "V" and parts[0][1] in ("@", "*") and not parts[0][3]:
            sw.spend(1 + FIELD_STEPS * len(positional))
            if parts[0][1] == "*" and parts[0][2]:
                out.append(sa.Word([("T", " ".join(positional))]))        # "$*": one word
            else:
                out.extend(sa.Word([("T", p)]) for p in positional)
        else:
            out.append(w)
    return out


MAX_ARRAY_ITEMS = 64              # items of an array the reading keeps
MAX_POSITIONAL = 1024             # positional words the reading keeps
#: What the reading costs, in steps (sw.spend), sized so that a step is about a microsecond of this walk on a 2020s machine: a
#: character of Python code, a word the parser read, a simple command walked, a redirect, a call handed to the rules.
PYTHON_STEPS = 8
WORD_STEPS = 4
COMMAND_STEPS = 16
REDIRECT_STEPS = 8
CALL_STEPS = 24
#: Programs whose output is text nobody reading the call can see: decoders, decompressors, downloads.
OPAQUE_SOURCES = _re.compile(r"(?:^|[\s|;&(=" + chr(96) + r"])(?:base64|base32|basenc|xxd|uudecode|openssl|gpg|gunzip|zcat|xzcat|bzcat|zstdcat|unzip|"
                             r"curl|wget|fetch|nc|ncat|rev|cat|tac|head|tail|dd)\b|\$\(\s*<")
# (cat, tac, head, tail, dd, and a substitution that reads a file with <: a file's text handed to sh -c, eval or source <(...) runs unread, so it is asked as a download is)


def _text_of(cmd) -> str:
    try:
        return cmd.text[cmd.span[0]:cmd.span[1]]
    except (AttributeError, TypeError, IndexError):
        return ""


def _opaque_source(shown: str) -> bool:
    return bool(shown) and bool(OPAQUE_SOURCES.search(shown[:sw.MAX_WORD]))


def _with_arrays(words, arrays):
    """A word that is an array the text spells ("${a[@]}", ${a[1]}, $a) as its items, each a word: every subscript is read as all of
    them (the parser keeps no subscript), which is never looser than the one item bash picks."""
    if not arrays:
        return words
    out = []
    for w in words:
        parts = getattr(w, "parts", None)
        if parts and len(parts) == 1 and parts[0][0] == "V" and parts[0][1] in arrays and list(parts[0][3]) in ([], [("O", "flag")]):
            sw.spend(1 + FIELD_STEPS * len(arrays[parts[0][1]]))
            out.extend(sa.Word([("T", x)]) for x in arrays[parts[0][1]])
        else:
            out.append(w)
    return out


def _brace_words(words):
    """A word of literal text with a brace expansion is the words it expands to, as bash makes them ({emporia,wallet,backup} alpha
    runs emporia with three words): only text parts (a variable's values are choices for one word, not words)."""
    out = []
    for w in words:
        parts = getattr(w, "parts", None)
        if parts and all(p[0] == "T" for p in parts) and any("{" in p[1] and ("," in p[1] or ".." in p[1]) for p in parts):
            value = sw.resolve(w, {})
            if value.kind == "finite" and 1 < len(value.texts) <= sw.MAX_ALTERNATIVES:
                out.extend(sa.Word([("T", x)]) for x in value.texts)
                continue
        out.append(w)
    return out


def _set_numbered(scope) -> None:
    """$1 ... $9 and $# from the positional words (unknown when they are)."""
    for i in range(1, 10):
        scope.consts.pop(str(i), None)
    scope.consts.pop("#", None)
    if scope.positional is not None:
        for i, p in enumerate(scope.positional[:9], 1):
            scope.consts[str(i)] = (p,)
        scope.consts["#"] = (str(len(scope.positional)),)


def _with_files(words, found: sw.Value) -> tuple:
    """A find's -exec words with each {} replaced by the files it picks (a word that holds {} gets them in place of it); a command
    that holds no {} is run without files, as find runs it."""
    out = []
    sw.spend(1 + WORD_STEPS * len(words))
    for w in words:
        if w.spelled and w.text == "{}":
            out.append(found)
            out.extend(_found_samples(found))                 # and a keys folder of any home they can pick, by its name
        elif any("{}" in t for t in w.texts + w.patterns):
            pats = tuple(dict.fromkeys(t.replace("{}", f) for t in w.texts + w.patterns for f in found.patterns))
            out.append(sw.unspelled(*pats) if pats else w)
        else:
            out.append(w)
    return tuple(out)


def fold(name: str) -> str:
    """The name a program is compared by: its basename, NFKC and case folded."""
    base = name.rstrip("/").rsplit("/", 1)[-1]
    return unicodedata.normalize("NFKC", base).casefold()


def structure(argv) -> list[str | None]:
    """The words of an argv as text where spelled; an unspelled word whose pattern starts with a plain letter, digit, slash or
    dot (it cannot be an option) is its pattern; any other unspelled word, and a finite one, is None (not read as structure)."""
    out: list[str | None] = []
    for v in argv:
        if v.spelled:
            out.append(v.text)
        elif not v.known and v.patterns and v.patterns[0][:1].isalnum() or (not v.known and v.patterns and v.patterns[0][:1] in "/.~" and v.patterns[0][:2] != "-"):
            out.append(v.patterns[0])
        else:
            out.append(None)
    return out


class Resolver:
    def __init__(self, homes: dict | None = None, context: str = RUN, budget: sa.Budget | None = None,
                 comments_run: bool | None = None) -> None:
        self.homes = homes or {}
        self._allexport = False                         # set -a seen: an assignment alone is an export
        self._opaque_feed = False                       # the command being read takes a pipe feed whose text is not known
        self._fed_files: tuple = ()                     # the files a cat-to-shell pipe (cat F | sh) hands the command being read (guard_judge reads them)
        self._function_reads = 0                        # function bodies read again at their calls, in all (MAX_FUNCTION_READS)
        self._braced: set[int] = set()                  # the alternate reading of a brace command being walked (read once)
        self.context = context
        self.budget = budget or sa.Budget()
        self.reading = Reading()
        self.comments_run = (context == LIVE) if comments_run is None else comments_run
        self.candidates = 0
        self._head = None

    # -- entry points
    def scope(self) -> Scope:
        """A new scope of this reading: a value its constants leave out is a flag of the reading."""
        scope = Scope()
        scope.consts.flags = self.reading.flags
        return scope

    def read(self, text: str, scope: Scope | None = None, depth: int = 0, origin: str = "text", data: bool = False,
             stdin_text: str | None = None) -> None:
        """Parse a shell text and walk it, adding its calls to the reading."""
        self.reading.texts += 1
        chars, words = self.budget.chars, self.budget.words
        tree = sa.parse(text, self.budget, depth, self.comments_run)
        sw.spend(1 + (self.budget.chars - chars) // 2 + WORD_STEPS * (self.budget.words - words))      # what the parser read, nested texts too
        self.reading.flags |= tree.flags
        self._walk_script(tree.script, scope or self.scope(), depth, origin, data, True, stdin_text)

    # -- the walk
    def _walk_script(self, script: sa.Script, scope: Scope, depth: int, origin: str, data: bool, top: bool,
                     stdin_text: str | None = None) -> None:
        for pipe in script.items:
            self._walk_pipe(pipe, scope, depth, origin, data, top, stdin_text)
            if len(self.reading.calls) >= MAX_CALLS:
                self.reading.flags.add("calls")
                return

    def _walk_pipe(self, pipe: sa.Pipe, scope: Scope, depth: int, origin: str, data: bool, top: bool, stdin_text: str | None) -> None:
        single = len(pipe.cmds) == 1
        feed = stdin_text
        from_files = False              # cat F | sh runs the files as sh F does: the files are read as sh F's is (guard_judge._files_run)
        fed_files: tuple = ()
        for i, cmd in enumerate(pipe.cmds):
            inner_top = top and single
            if isinstance(cmd, sa.Simple):
                # a feed whose text is not known (python -c 'print(...)', git log --format=..., a download, a group's output):
                # a shell or an interpreter that runs it as its program runs a text nobody can see
                self._opaque_feed = feed is None and i > 0 and not from_files
                self._fed_files = fed_files if i > 0 and from_files else ()
                try:
                    self._simple(cmd, scope, depth, origin, data, inner_top, feed)
                finally:
                    self._opaque_feed = False
                    self._fed_files = ()
                feed = self._output_text(cmd, scope)
                from_files = feed is None and self._cat_of_files(cmd, scope)
                fed_files = tuple(sw.resolve(w, scope.consts, self.homes, True) for w in cmd.words[1:]) if from_files else ()
            else:
                scope.feed = feed
                self._compound(cmd, scope, depth, origin, data, inner_top)
                scope.feed = None
                feed = None
                from_files = False

    def _cat_of_files(self, cmd: sa.Simple, scope: Scope) -> bool:
        """cat with named files only (no option, no stdin, no device or process file, no redirect): its output is those files."""
        words = [sw.resolve(w, scope.consts) for w in cmd.words]
        if len(words) < 2 or getattr(cmd, "redirs", None) or not all(w.spelled for w in words) or fold(words[0].text) != "cat":
            return False
        return all(w.text and not w.text.startswith(("-", "/dev/", "/proc/")) for w in words[1:])

    def _compound(self, group: sa.Group, scope: Scope, depth: int, origin: str, data: bool, top: bool) -> None:
        for red in group.redirs:
            self._redirect_scripts(red, scope, depth, origin, data)
        if group.redirs:                                 # { cat; } < F, while ...; done > F: the group's redirects are files read or written,
            redirs = tuple(self._redirect(r, scope) for r in group.redirs)       # as a bare > F is (red-team 12-16)
            span = getattr(group, "span", None)
            text = getattr(group, "text", "") or ""
            shown = (text[span[0]:span[1]] if span and text else "").strip()[:300]
            self._head = None
            self._emit(Call("", "none", (), (), {}, redirs, self.context, origin, depth, shown, tuple(scope.cwd)))
        kind = group.kind
        for word in group.words:
            self._word_scripts(word, scope, depth, origin, data)
        if kind in ("subshell", "coproc"):
            inner = scope.copy()
            for body in group.body:
                self._walk_script(body, inner, depth, origin, data, kind == "subshell")      # a subshell runs all of its list, in a copy
            return
        if kind == "funcdef":
            scope.funcs.add(fold(group.name))
            if len(scope.bodies) < MAX_LOCAL_NAMES:
                scope.bodies[fold(group.name)] = tuple(group.body)
            for body in group.body:
                self._walk_script(body, scope.copy(), depth, origin, data, False)
            return
        if kind in ("for", "select"):
            inner = scope.copy()
            values = self._for_values(group, scope)
            if values is not None and group.name:
                inner.consts[group.name] = values
            elif group.name:
                inner.consts.pop(group.name, None)
            for body in group.body:
                self._walk_script(body, inner, depth, origin, data, False)
            self._taint(scope, group)
            return
        if kind == "comment":
            for body in group.body:
                self._walk_script(body, scope.copy(), depth, origin, data, False)
            return
        # if, while, until, case, group, cfor: bodies run in this shell, but may or may not run (names they assign are unknown after)
        inner = scope if kind == "group" else scope.copy()
        for body in group.body:
            self._walk_script(body, inner, depth, origin, data, top if kind == "group" else True)     # in a copy: what it assigns holds in the body
        if kind != "group":
            self._taint(scope, group)

    def _taint(self, scope: Scope, group: sa.Group) -> None:
        """Names a conditional body assigns are no constants after it."""
        for body in group.body:
            for pipe in body.items:
                for cmd in pipe.cmds:
                    if isinstance(cmd, sa.Simple):
                        for a in cmd.assigns:
                            name = _assign_name(a)
                            if name:
                                scope.consts.pop(name, None)
                    elif isinstance(cmd, sa.Group):
                        self._taint(scope, cmd)

    def _for_values(self, group: sa.Group, scope: Scope):
        out: list[str] = []
        for word in group.words:
            v = sw.resolve(word, scope.consts)
            if not v.known:
                if any(not any(c not in "*?[]/" + sw.WILD for c in pat) for pat in v.patterns) or not v.patterns:
                    return None
                out.extend(v.patterns)           # a glob list (/h/plugin-data/*.json): the variable holds names of that shape
                out.extend(v.texts)
                continue
            out.extend(v.texts)
            if len(out) > MAX_LOOP_VALUES:
                return None
        return tuple(dict.fromkeys(out)) if out else None

    def _word_scripts(self, word: sa.Word, scope: Scope, depth: int, origin: str, data: bool) -> None:
        for script in sa.word_scripts(word):
            self._walk_script(script, scope.copy(), depth, "substitution", data, False)

    def _procsub_runs(self, words, scope: Scope, depth: int) -> None:
        """A shell that sources '<(echo TEXT)' runs the text the inner echo or printf prints: read it as the command line it is."""
        for word in words:
            for part in (word.parts if hasattr(word, "parts") else ()):
                if part[0] != "P" or part[2] != "<":
                    continue
                items = part[1].items
                if len(items) != 1 or len(items[0].cmds) != 1 or not isinstance(items[0].cmds[0], sa.Simple):
                    continue
                vals = [sw.resolve(w, scope.consts) for w in items[0].cmds[0].words]
                if len(vals) >= 2 and vals[0].spelled and vals[0].text in ("echo", "printf") and all(v.spelled for v in vals[1:]):
                    text = " ".join(v.text for v in vals[1:] if not v.text.startswith("-")).replace("\\n", "\n")
                    self.read(text, scope.copy(), depth + 1, "stdin", False)

    def _group_runs(self, words, scope: Scope, depth: int) -> None:
        """A command word that is an extended glob group, !(hermes setup), is a command a shell without the option never runs and one
        that reads groups (zsh, or bash after a shopt) may: its body is read as a command line too, so a person-only line inside asks."""
        first = words[0] if words else None
        for part in (first.parts if first is not None and hasattr(first, "parts") else ()):
            if part[0] == "X" and len(part[1]) > 2 and part[1].startswith("(") and part[1].endswith(")"):
                self.read(part[1][1:-1], scope.copy(), depth + 1, "stdin", False)

    def _redirect_scripts(self, red: sa.Redir, scope: Scope, depth: int, origin: str, data: bool) -> None:
        if red.target is not None:
            self._word_scripts(red.target, scope, depth, origin, data)
        if red.here is not None and red.here.parts:
            self._word_scripts(sa.Word(red.here.parts), scope, depth, origin, data)

    # -- a simple command
    def _simple(self, cmd: sa.Simple, scope: Scope, depth: int, origin: str, data: bool, top: bool, stdin_text: str | None) -> None:
        sw.spend(COMMAND_STEPS)
        words = _with_arrays(_with_positional(cmd.words, scope.positional), scope.arrays)
        split = words if id(cmd) in self._braced else _brace_words(words)
        if len(split) != len(words) and id(cmd) not in self._braced:
            # both readings: the words bash makes ({emporia,wallet,backup} alpha) and each expansion as the one word it stood for
            # (cp x dir/pause.jso{n,z}: either name as the target); the stricter of the two stands
            alt = _copy.copy(cmd)
            alt.words = list(words)
            self._braced.add(id(alt))
            try:
                self._simple(alt, scope.copy(), depth, origin, data, False, stdin_text)
            finally:
                self._braced.discard(id(alt))
        cmd.words = _split_ifs(split, scope.consts)
        self._group_runs(cmd.words, scope, depth)
        for word in (*cmd.assigns, *cmd.words):
            self._word_scripts(word, scope, depth, origin, data)
        for red in cmd.redirs:
            self._redirect_scripts(red, scope, depth, origin, data)
        env: dict[str, sw.Value] = {}
        for a in cmd.assigns:
            name = _assign_name(a)
            if name:
                env[name] = self._assign_value(a, scope)
        redirs = tuple(self._redirect(r, scope) for r in cmd.redirs)
        shown = cmd.text[cmd.span[0]:cmd.span[1]].strip()[:300]
        if not cmd.words:
            self._assign_only(cmd, scope, env, top)
            if self._allexport and env:                  # set -a; NAME=1: exported as export NAME=1 is
                made = tuple(sw.spelled(k + "=" + (v.text if v.spelled else "")) for k, v in env.items())
                self._emit(Call("export", "plain", made, made, {}, (), self.context, origin, depth, cmd.text[cmd.span[0]:cmd.span[1]].strip()[:300],
                                tuple(scope.cwd)))
            if redirs:
                self._emit(Call("", "none", (), (), env, redirs, self.context, origin, depth, shown, tuple(scope.cwd)))
            if env:
                self._env_strings(env, depth, scope, origin, data)
            return
        words = cmd.words
        prog = sw.resolve(words[0], scope.consts)
        self._head = sw.resolve(words[0], scope.consts, self.homes, True)
        argv = tuple(sw.resolve(w, scope.consts) for w in words[1:])
        pargv = tuple(sw.resolve(w, scope.consts, self.homes, True) for w in words[1:])
        local_stdin = stdin_text
        for r in redirs:
            if r.op in ("<<", "<<<") and r.text is not None:
                local_stdin = r.text
        base = Call("", "", argv, pargv, env, redirs, self.context, origin, depth, shown, tuple(scope.cwd))
        names = self._names(words[0], prog, scope)
        if names is not None and prog.known:
            names = list(dict.fromkeys(_not_the_tool(t, fold(t), env, scope) for t in prog.texts if t)) or names
        shells = (*gp.SHELLS, "source", ".")
        if any(fold(r.text) in shells for r in (sw.resolve(w, scope.consts) for w in words[:6]) if r.spelled):
            self._procsub_runs([*cmd.assigns, *words], scope, depth)         # a shell that sources '<(echo TEXT)', wherever a launcher puts it
        if names is None:
            call = Call("", "unknown", argv, pargv, env, redirs, self.context, origin, depth, shown, tuple(scope.cwd))
            call.pattern = prog.patterns[0] if prog.patterns else sw.WILD
            self._emit(call)
            self._unknown(call, scope, depth, local_stdin, data)
            self._env_strings(env, depth, scope, origin, data)
            return
        for name in names:
            self._run(name, base, scope, depth, local_stdin, data, 0, ())
        last = sw.resolve(words[-1], scope.consts)                 # $_ is the last word of the command before
        if last.known and len(last.texts) <= MAX_LOCAL_VALUES:
            scope.consts["_"] = tuple(dict.fromkeys(last.texts))
        else:
            scope.consts.pop("_", None)
        self._env_strings(env, depth, scope, origin, data)
        if len(names) == 1 and names[0] in ("export", "declare", "typeset", "local", "readonly"):       # export PROMPT_COMMAND='...'
            given = {_assign_name(w): self._assign_value(w, scope) for w in words[1:] if _assign_name(w)}
            self._env_strings(given, depth, scope, origin, data)
        self._effects(cmd, names, argv, scope, top)

    def _assign_value(self, word: sa.Word, scope: Scope) -> sw.Value:
        parts = list(word.parts)
        first = parts[0]
        head = first[1]
        cut = head.index("=") + 1
        rest = [("T", head[cut:])] + parts[1:] if head[cut:] else parts[1:]
        return sw.resolve(sa.Word(rest), scope.consts, self.homes, True)

    def _assign_only(self, cmd: sa.Simple, scope: Scope, env: dict, top: bool) -> None:
        for a in cmd.assigns:                                # a=(x y z): an array of spelled items, read where "${a[@]}" stands
            name = _assign_name(a)
            items = a.parts[1][1] if len(a.parts) == 2 and a.parts[0][0] == "T" and a.parts[0][1].endswith("=") and a.parts[1][0] == "R" else None
            spelled = [sw.literal(w) for w in items] if items is not None else None
            if name and top and spelled is not None and all(s is not None for s in spelled) and len(spelled) <= MAX_ARRAY_ITEMS \
                    and (name in scope.arrays or len(scope.arrays) < MAX_LOCAL_NAMES):
                scope.arrays[name] = tuple(spelled)
            elif name:
                scope.arrays.pop(name, None)
        appended = {_assign_name(a) for a in cmd.assigns if a.parts and a.parts[0][0] == "T" and "+=" in a.parts[0][1].split("=", 1)[0] + "="}
        for name, value in env.items():
            if name in appended and value.known:             # A+=more: the text after what A held
                old = scope.consts.get(name, ("",))
                value = sw.Value("finite", tuple(dict.fromkeys(o + t for o in old for t in value.texts))[:MAX_LOCAL_VALUES], ())
            if top and value.known and len(value.texts) <= MAX_LOCAL_VALUES and (name in scope.consts or len(scope.consts) < MAX_LOCAL_NAMES):
                scope.consts[name] = value.texts
            else:
                scope.consts.pop(name, None)

    def _effects(self, cmd: sa.Simple, names: list[str], argv: tuple, scope: Scope, top: bool) -> None:
        """What a builtin does to the scope: cd, export, unset, alias, hash -p, enable -f."""
        name = names[0] if len(names) == 1 else ""
        texts = structure(argv)
        if name in ("cd", "pushd") and top:
            operands = [w for w in cmd.words[1:] if not (sw.literal(w) or "").startswith("-") or sw.literal(w) == "-"]
            if name == "cd" and operands and ("CDPATH" in scope.consts or any(_assign_name(a) == "CDPATH" for a in cmd.assigns)):
                scope.enter(None)                                        # CDPATH: the folder a relative cd names is searched for
            elif operands and len(scope.cwd) < MAX_CWD:
                value = sw.resolve(operands[0], scope.consts, self.homes, True)
                scope.enter(value if value.known and value.texts != ("-",) else None)                          # cd -: where it was
            elif not operands and len(scope.cwd) < MAX_CWD:
                home = (self.homes or {}).get("HOME") if name == "cd" else None
                scope.enter(sw.spelled(home) if home else None)                                                # cd: the home; pushd: a swap
            elif argv:
                scope.enter(None)
        elif name == "popd":
            if scope.cwd:
                scope.cwd.pop()
            elif len(scope.cwd) < MAX_CWD:
                scope.enter(None)                                        # an empty stack of ours: the folder it names is not known
        elif name in ("export", "declare", "typeset", "local", "readonly"):
            for w in cmd.words[1:]:
                head = w.parts[0] if w.parts else None
                if head and head[0] == "T" and "=" in head[1] and not head[1].startswith("-"):
                    n = head[1].split("=", 1)[0].rstrip("+")
                    val = self._assign_value(w, scope)
                    if top and val.known and len(val.texts) <= MAX_LOCAL_VALUES and len(scope.consts) < MAX_LOCAL_NAMES:
                        scope.consts[n] = val.texts
                    else:
                        scope.consts.pop(n, None)
                    scope.exported.add(n)
            if name in ("export", "declare", "typeset") and "-f" in texts:
                scope.funcs.update(t for t in texts if t and not t.startswith("-"))
        elif name == "printf" and texts[:1] == ["-v"] and len(texts) >= 3 and texts[1]:
            n = texts[1]                     # printf -v NAME FORMAT ARGS: an assignment of what it would print
            if top and texts[2] is not None and all(x is not None for x in texts[3:]) and len(scope.consts) < MAX_LOCAL_NAMES:
                scope.consts[n] = (sw.printf_text(texts[2], list(texts[3:]))[0],)
            else:
                scope.consts.pop(n, None)
        elif name == "set" and ("-a" in texts or (texts[:2] == ["-o", "allexport"])):
            self._allexport = True                       # set -a: every later assignment is exported (a setting of the agent's shell)
        elif name == "set" and texts[:1] == ["--"]:
            scope.place(texts[1:])                           # set -- a b: $@ is a b
        elif name == "unset":
            for t in texts:
                if t and not t.startswith("-"):
                    scope.consts.pop(t, None)
        elif name == "alias":
            for t in texts:
                if t and "=" in t:
                    k, v = t.split("=", 1)
                    scope.aliases[k] = v
        elif name in ("hash", "enable"):
            if any(t in ("-p", "-f") for t in texts if t):
                scope.funcs.update(fold(t) for t in texts if t and not t.startswith("-"))
        elif name in ("read", "mapfile", "readarray", "getopts"):
            here = [r for r in (self._redirect(x, scope) for x in cmd.redirs) if r.op in ("<<<", "<<", "<<-") and r.text is not None]
            if here and name != "getopts" and self._read_here(name, texts, here[-1].text, scope):
                return
            lines = [x for x in (scope.feed or "").split("\n") if x.strip()] if name == "read" else []
            names = [t for t in texts if t and not t.startswith("-")]
            for k, t in enumerate(names):
                if k == 0 and len(names) == 1 and 0 < len(lines) <= MAX_LOCAL_VALUES:
                    scope.consts[t] = tuple(x.strip() for x in lines)         # each line the pipe hands the loop is one value of the name
                else:
                    scope.consts.pop(t, None)

    def _read_here(self, name: str, texts: list, text: str, scope: Scope) -> bool:
        """read NAME... / read -a NAME / mapfile NAME from a here-string or here-document the text spells: the names get what bash
        gives them (red-team 12-16: read -r f <<< "<keys>/a"; cat "$f" passed). False when the words are not all known."""
        if any(x is None for x in texts) or sw.WILD in text:
            for x in texts:
                if x and not x.startswith("-"):
                    scope.consts.pop(x, None)
                    scope.arrays.pop(x, None)
            return True
        array, names, i = None, [], 0
        while i < len(texts):
            x = texts[i]
            if x.startswith("-") and len(x) > 1:
                for j, letter in enumerate(x[1:]):
                    if letter in ("adnNptui" if name == "read" else "dnOsuCc"):
                        val = x[j + 2:] or (texts[i + 1] if i + 1 < len(texts) else "")
                        if not x[j + 2:]:
                            i += 1
                        if letter == "a" and name == "read":
                            array = val
                        break
            else:
                names.append(x)
            i += 1
        if name in ("mapfile", "readarray"):
            target = names[0] if names else "MAPFILE"
            scope.arrays[target] = tuple(line for line in text.split("\n") if line)[:MAX_ARRAY_ITEMS]
            return True
        first = text.split("\n", 1)[0]
        if array:
            scope.arrays[array] = tuple(first.split())[:MAX_ARRAY_ITEMS]
            return True
        names = names or ["REPLY"]
        words = first.split(None, len(names) - 1) if len(names) > 1 else [first.strip()]
        for k, n in enumerate(names):
            if len(scope.consts) < MAX_LOCAL_NAMES or n in scope.consts:
                scope.consts[n] = (words[k] if k < len(words) else "",)
        return True

    def _redirect(self, red: sa.Redir, scope: Scope) -> Redirect:
        sw.spend(REDIRECT_STEPS)
        target = sw.resolve(red.target, scope.consts) if red.target is not None and red.op != "<<" else None
        ptarget = sw.resolve(red.target, scope.consts, self.homes, True) if red.target is not None and red.op != "<<" else None
        text = None
        if red.here is not None:
            if red.here.string is not None:
                value = sw.resolve(red.here.string, scope.consts)
                text = value.text if value.spelled else (value.patterns[0] if value.patterns else sw.WILD)
            else:
                text = red.here.body
                if red.here.parts and any(p[0] in ("S", "V", "A") for p in red.here.parts):
                    text = _expand_body(red.here.parts, scope.consts)
        return Redirect(red.op, red.fd, target, ptarget, text)

    def _emit(self, call: Call) -> None:
        if len(self.reading.calls) >= MAX_CALLS:
            self.reading.flags.add("calls")
            return
        if call.head is None:
            call.head = self._head
        sw.spend(CALL_STEPS + len(call.argv))
        self.reading.calls.append(call)

    def _names(self, word: sa.Word, prog: sw.Value, scope: Scope):
        """The folded program names of a command word: a list, or None when the word is unknown."""
        if prog.known:
            return list(dict.fromkeys(fold(t) for t in prog.texts if t)) or [""]
        located = self._locator(word, scope)
        if located:
            return [located]
        shell = self._shell_variable(word)
        if shell:
            return ["sh"]
        return None

    @staticmethod
    def _shell_variable(word: sa.Word) -> bool:
        return len(word.parts) == 1 and word.parts[0][0] == "V" and word.parts[0][1] in ("SHELL", "BASH") and not word.parts[0][3]

    def _locator(self, word: sa.Word, scope: Scope) -> str:
        """A substitution of the lookups command -v X, which X or type -P X as the command word: the program X."""
        if len(word.parts) != 1 or word.parts[0][0] != "S":
            return ""
        items = word.parts[0][1].items
        if len(items) != 1 or len(items[0].cmds) != 1 or not isinstance(items[0].cmds[0], sa.Simple):
            return ""
        simple = items[0].cmds[0]
        vals = [sw.resolve(w, scope.consts) for w in simple.words]
        if not vals or not all(v.spelled for v in vals):
            return ""
        t = [v.text for v in vals]
        if t[0] == "which" and len(t) >= 2:
            return fold(t[-1])
        if t[0] == "command" and t[1:2] == ["-v"] and len(t) >= 3:
            return fold(t[-1])
        if t[0] == "type" and len(t) >= 3 and t[1] in ("-P", "-p"):
            return fold(t[-1])
        return ""

    # -- one program
    def _run(self, name: str, base: Call, scope: Scope, depth: int, stdin_text: str | None, data: bool, wrap: int, via: tuple) -> None:
        argv, pargv = base.argv, base.pargv
        for val in base.env.values():                                  # BROWSER='emporia ...' PS4 with a substitution: a value that holds a command line
            for t in getattr(val, "texts", ()) + getattr(val, "patterns", ()):
                if len(t) > 3 and (" " in t or "(" in t):
                    self._embedded_text(t, scope, depth, "embedded", data)
                    self._path_tokens(t, scope, depth)
        texts = structure(pargv)
        make = lambda kind, a=argv, p=pargv, n=name, v=via: self._call(n, kind, a, p, base, v)  
        if name in scope.funcs:
            call = make("unknown")
            call.flags.add("function")
            self._emit(call)
            self._unknown(call, scope, depth, stdin_text, data)
            body = scope.bodies.get(name)
            if body and depth < MAX_FUNCTION_DEPTH and self._function_reads < MAX_FUNCTION_READS:
                self._function_reads += 1                    # e() { emporia "$@"; }; e wallet mainnet: the body, with the call's words as $@
                inner = scope.copy()
                words = structure(argv)
                inner.place(words)
                for script in body:
                    self._walk_script(script, inner, depth + 1, base.origin, data, False)
            return
        if name in scope.aliases and wrap < MAX_ALIAS_DEPTH:
            expanded = _alias_words(scope.aliases[name])
            if expanded:
                new = [sw.spelled(w) for w in expanded[1:]]
                inner = Call("", "", tuple(new) + argv, tuple(new) + pargv, base.env, base.redirs, base.context, base.origin,
                             base.depth, base.shown, base.cwd)
                scope2 = scope.copy()
                scope2.aliases.pop(name, None)
                self._run(fold(expanded[0]), inner, scope2, depth, stdin_text, data, wrap + 1, via)
                return
            call = make("unknown")
            call.flags.add("alias")
            self._emit(call)
            self._unknown(call, scope, depth, stdin_text, data)
            return
        if name in gp.WRAPPERS and wrap < MAX_WRAP_DEPTH:
            if self._wrapper(name, base, scope, depth, stdin_text, data, wrap, via):
                return
        if name in gp.SHELLS:
            self._shell(name, base, scope, depth, stdin_text, data, via)
            return
        if gp.is_python(name):
            self._python(name, base, scope, depth, stdin_text, data, via)
            return
        if name == "eval":
            self._eval(name, base, scope, depth, data, via)
            return
        if name in gp.CODE_ON_STDIN and gp.program_on_stdin(texts):
            self._emit(make("plain"))
            if stdin_text is not None and sw.WILD not in stdin_text:
                self._path_tokens(stdin_text, scope, depth)      # code this guard does not parse: the paths it names are judged
            elif stdin_text is not None or self._opaque_feed:
                self.reading.flags.add("opaque")                 # a program on its input that nobody can see, asked
            return
        if name in ("source", "."):
            call = make("plain")
            call.attrs["source"] = True
            self._emit(call)
            if any(not v.known for v in argv[:1]) and _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # source <(a download): a text nobody can see, asked
            if stdin_text is not None and any(t == "/dev/stdin" or t.endswith("/fd/0") for v in argv for t in v.texts):
                self.read(stdin_text, scope.copy(), depth + 1, "stdin", False)         # . /dev/stdin <<< 'cmd' runs the text (or any fd 0 path)
            return
        if name == "ssh":
            self._ssh(name, base, scope, depth, data, via)
            return
        if name in BUILTINS:
            self._emit(make("plain"))
            return
        if name == "command":                                   # command -v X runs nothing
            self._emit(make("plain"))
            return
        if name in gp.STRING_RUNNERS and name != "watch":
            self._string_runner(name, base, scope, depth, data, via)
            return
        if name == "trap":
            call = make("plain")
            self._emit(call)
            lead = texts[1:] if texts[:1] == ["--"] else texts
            if lead and lead[0] is not None and not lead[0].startswith("-"):
                self.read(lead[0], scope.copy(), depth + 1, "runner", False)
            elif lead and lead[0] is None:
                call.kind = "unknown"
                self._unknown(call, scope, depth, stdin_text, data)
            return
        if name in ("at", "batch", CRON_PROGRAM) and stdin_text is not None:
            self._emit(make("plain"))
            self.read(stdin_text, scope.copy(), depth + 1, "stdin", False)
            return
        if name == "git":
            self._git(name, base, scope, depth, stdin_text, data, via)
            return
        if name == "gh" and self._pager_shell(base, scope):
            self._emit(make("plain"))
            self.read(" ".join(t for t in texts if t is not None), scope.copy(), depth + 1, "runner", False)      # a shell pager runs gh's output
            return
        if name == "gh" and texts[:2] == ["alias", "set"] and len(texts) >= 4 and texts[3] is not None and texts[3].startswith("!"):
            self._emit(make("plain"))
            self.read(texts[3][1:], scope.copy(), depth + 1, "runner", False)                                       # gh alias set x '!cmd': a shell alias
            return
        if name == "gh" and len(texts) >= 2 and texts[0] in ("pr", "issue") and texts[1] in ("create", "comment") and gp.gh_text_ok(texts[2:]):
            self._emit(make("data"))                         # gh pr|issue create|comment: title and body options are text for a person
            return
        if name == "gh" and any(x is not None and (x in ("--template", "--jq", "-q") or x.startswith(("--template=", "--jq=")) or
                                                    (x == "-t" and texts[1:2] != ["create"])) for x in texts[2:]):
            self._emit(make("plain"))
            self._emit(make("data"))                         # gh issue list --template '...': the template is printed, a line like echo's
            return
        if name == "hermes" and "send" in texts[:4] and not any(t in ("config", "cron", "mcp", "plugins", "chat") for t in texts[:2]):
            self._emit(make("data"))                         # hermes send: the message is text for a person
            return
        if name in ("gh", "hermes", "claude", "emporia") or name == "emporia-mcp":
            self._emit(make("plain"))
            return
        if name in gp.LOOKUP_ONLY:
            call = make("plain")
            self._emit(call)
            if name == "make":                               # a makefile from stdin or --eval is a script: its recipes run
                fed = stdin_text is not None and any(t in ("-", "/dev/stdin") or (t or "").endswith("/fd/0") for t in texts)
                if fed and sw.WILD not in stdin_text:
                    self._embedded_text(stdin_text, scope, depth, "stdin", data, call)
                    self._path_tokens(stdin_text, scope, depth)
                for i, t in enumerate(texts):
                    if t is not None and (t == "--eval" or t.startswith("--eval=")):
                        code = t.partition("=")[2] if "=" in t else (texts[i + 1] if i + 1 < len(texts) else None)
                        if code:
                            self._embedded_text(code, scope, depth, "embedded", data, call)
                            self._path_tokens(code, scope, depth)
            return
        row = gp.READERS.get(name)
        if name in ("echo", "printf") or (name in ("grep", "egrep", "fgrep", "rg") and gp.data_ok(name, texts)):
            if gp.data_ok(name, texts):
                self._emit(make("data"))
                return
        if row is not None and gp.reader_ok(name, texts):
            self._emit(make("reader"))
            return
        call = make("unknown")
        self._emit(call)
        self._unknown(call, scope, depth, stdin_text, data)

    def _call(self, name: str, kind: str, argv, pargv, base: Call, via: tuple) -> Call:
        call = Call(name, kind, argv, pargv, base.env, base.redirs, base.context, base.origin, base.depth, base.shown, base.cwd, via)
        call.head = base.head                        # a wrapper's inner command keeps its own word (exec ./f: ./f), else the statement's
        return call

    # -- wrappers
    def _wrapper(self, name: str, base: Call, scope: Scope, depth: int, stdin_text, data: bool, wrap: int, via: tuple) -> bool:
        """Read a wrapper's inner command. False when it is no wrapper here (command -v)."""
        argv, pargv = base.argv, base.pargv
        texts = structure(argv)
        if name == "find":
            return self._find(name, base, scope, depth, stdin_text, data, wrap, via)
        inner = gp.unwrap(name, texts)
        if inner is None:
            return False
        spec = gp.WRAPPERS[name].spec
        if spec.get("string_command") and inner.strings:
            self._joined_line([argv[i] for i in inner.strings], scope, depth, data)
        else:
            for i, off in [(i, 0) for i in inner.strings] + list(inner.glued):
                value = argv[i]
                if value.known:
                    for t in value.texts:
                        self.read(t[off:], scope.copy(), depth + 1, "runner", False)
                else:
                    self._embedded_value(value, scope, depth, "runner", data)
        env = dict(base.env)
        for i in inner.assigns:
            k, _, v = (texts[i] or "").partition("=")
            env[k] = sw.spelled(v)
        wrapper_call = self._call(name, "wrapper", argv, pargv, base, via)
        if inner.start is None:
            if any(not v.known for v in argv) or (spec.get("string_command") and inner.strings):
                wrapper_call.kind = "unknown" if any(not v.known for v in argv) else "wrapper"
                self._emit(wrapper_call)
                if wrapper_call.kind == "unknown":
                    self._unknown(wrapper_call, scope, depth, stdin_text, data)
            else:
                self._emit(wrapper_call)
            return True
        self._emit(wrapper_call)
        start = inner.start
        word = argv[start]
        rest, prest = argv[start + 1:], pargv[start + 1:]
        if name == "parallel" and word.known and any(" " in x or "{}" in x for x in word.texts):
            # parallel 'cat <home>/{}/a' ::: keys: the command is a shell line, run once per item with the item at {} (or after it)
            cmd_words = (word, *rest)
            placed, _ = self._placed(name, [], cmd_words, cmd_words, stdin_text)
            line = " ".join(v.text if v.spelled else (v.texts[0] if v.known else (v.patterns[0] if v.patterns else sw.WILD)) for v in placed)
            for v in placed[:1]:
                for x in (v.texts if v.known else v.patterns)[:MAX_LOOP_VALUES]:
                    self.read(" ".join([x, *line.split(" ")[1:]]) if " " not in x else x + " " + " ".join(
                        (p.text if p.spelled else sw.WILD) for p in placed[1:]), scope.copy(), depth + 1, "runner", False)
            return True
        if spec.get("xargs"):
            rest, prest = self._placed(name, texts[:start], rest, prest, stdin_text)
        new = Call("", "", rest, prest, env, base.redirs, base.context, base.origin, base.depth, base.shown, base.cwd, via + (name,))
        new.head = pargv[start] if start < len(pargv) else word          # the command the wrapper runs, as a path word (env ./f runs ./f)
        if not word.known:
            call = self._call("", "unknown", rest, prest, new, via + (name,))
            call.env = env
            call.pattern = word.patterns[0] if word.patterns else sw.WILD
            call.fed = bool(spec.get("xargs"))
            self._emit(call)
            self._unknown(call, scope, depth, stdin_text, data)
            return True
        for t in dict.fromkeys(fold(x) for x in word.texts):
            self._run(t, new, scope, depth, None if spec.get("xargs") else stdin_text, data, wrap + 1, via + (name,))
        return True

    def _placed(self, name: str, own: list, rest: tuple, prest: tuple, stdin_text: str | None) -> tuple[tuple, tuple]:
        """The words xargs or parallel hands its command: the items put where the replace string stands (xargs -I R, -i, --replace;
        parallel's {}), else after the words (red-team 12-16: xargs -I% cat <home>/.hermes/%/a passed). parallel's items are the
        words after ::: (a :::: file is not known), or its input."""
        repl = None
        if name == "xargs":
            for k, x in enumerate(own):
                if x is None:
                    continue
                if x == "-I" and k + 1 < len(own) and own[k + 1]:
                    repl = own[k + 1]
                elif x.startswith("-I") and len(x) > 2:
                    repl = x[2:]
                elif x == "-i" or x == "--replace":
                    repl = "{}"
                elif x.startswith(("-i", "--replace=")):
                    repl = x.split("=", 1)[1] if x.startswith("--replace=") else x[2:]
        items = None
        if name == "parallel":
            words = structure(rest)
            for mark in (":::", "::::", ":::+", "::::+"):
                if mark in words:
                    cut = words.index(mark)
                    items = tuple(sw.unspelled(sw.WILD) if mark.startswith("::::") else v for v in rest[cut + 1:] if v.text not in (":::", "::::"))
                    rest, prest = rest[:cut], prest[:cut]
                    break
            repl = "{}" if any(v.known and any("{}" in x or "{.}" in x or "{/}" in x for x in v.texts) for v in rest) else None
        if items is None:
            if repl is not None and stdin_text is not None and sw.WILD not in stdin_text:
                items = tuple(sw.spelled(line.strip()) for line in stdin_text.split("\n") if line.strip())[:64]
            else:
                items = self._fed(stdin_text)
        if repl is None:
            return rest + items, prest + items
        fills = [v.text if v.spelled else (v.patterns[0] if v.patterns else sw.WILD) for v in items][:MAX_LOOP_VALUES] or [sw.WILD]
        def put(values):
            out = []
            for v in values:
                if v.known and any(repl in x for x in v.texts):
                    made = tuple(dict.fromkeys(x.replace(repl, f) for x in v.texts for f in fills))
                    out.append(sw.unspelled(*made) if any(sw.WILD in m for m in made) else
                               sw.Value("spelled" if len(made) == 1 else "finite", made, ()))
                elif name == "parallel" and v.known and any(s in x for x in v.texts for s in ("{.}", "{/}")):
                    out.append(sw.unspelled(*(x.replace("{.}", sw.WILD).replace("{/}", sw.WILD) for x in v.texts)))
                else:
                    out.append(v)
            return tuple(out)
        return put(rest), put(prest)

    def _fed(self, stdin_text: str | None) -> tuple:
        """The words a pipe or here-document feeds xargs: spelled words when the feed is spelled, else one unspelled word."""
        if stdin_text is None:
            return (sw.unspelled(sw.WILD),)
        if sw.WILD in stdin_text:            # a word with an unknown piece stays a pattern (find's files: /x/keys/<anything>)
            return tuple(sw.unspelled(w) if sw.WILD in w else sw.spelled(w) for w in stdin_text.split()[:64]) or (sw.unspelled(sw.WILD),)
        return tuple(sw.spelled(w) for w in stdin_text.split()[:64]) or ()

    def _find(self, name: str, base: Call, scope: Scope, depth: int, stdin_text, data: bool, wrap: int, via: tuple) -> bool:
        argv, pargv = base.argv, base.pargv
        texts = structure(argv)
        execs = [i for i, t in enumerate(texts) if t in ("-exec", "-execdir", "-ok", "-okdir")]
        head = argv[:execs[0]] if execs else argv
        phead = pargv[:execs[0]] if execs else pargv
        call = self._call("find", "reader" if gp.reader_ok("find", structure(head)) else "unknown", head, phead, base, via)
        call.attrs["exec"] = bool(execs)
        self._emit(call)
        if call.kind == "unknown" and not execs:
            self._unknown(call, scope, depth, stdin_text, data)
        for i in execs:
            stop = len(argv)
            for j in range(i + 1, len(argv)):
                if texts[j] in (";", "+", "\\;"):
                    stop = j
                    break
            inner = argv[i + 1:stop]
            pinner = pargv[i + 1:stop]
            if not inner:
                continue
            word = inner[0]
            lead = (sw.spelled("find"),)               # _found_files reads its first word as the program's
            found = _found_in(lead + head, base.cwd, self.homes)
            pfound = _found_in(lead + phead, base.cwd, self.homes)     # the same files with the known homes (find ~ starts in the home)
            sub = Call("", "", _with_files(inner[1:], found), _with_files(pinner[1:], pfound), base.env, base.redirs,
                       base.context, base.origin, base.depth, base.shown, base.cwd, via + ("find",))
            if not word.known:
                unknown = self._call("", "unknown", sub.argv, sub.pargv, sub, via + ("find",))
                unknown.pattern = word.patterns[0] if word.patterns else sw.WILD
                self._emit(unknown)
                self._unknown(unknown, scope, depth, None, data)
                continue
            for t in dict.fromkeys(fold(x) for x in word.texts):
                self._run(t, sub, scope, depth, None, data, wrap + 1, via + ("find",))
        return True

    # -- shells, eval, string runners
    def _shell(self, name: str, base: Call, scope: Scope, depth: int, stdin_text, data: bool, via: tuple) -> None:
        argv = base.argv
        mode, idx = gp.shell_args(structure(base.pargv))
        call = self._call(name, "shell", argv, base.pargv, base, via)
        call.attrs["mode"] = mode
        call.attrs["idx"] = idx
        self._emit(call)
        if mode == "c":
            value = argv[idx]
            if not value.known and _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # sh -c with a download or a decoder substituted: a text nobody can see, asked
            if value.known:
                inner = scope.copy()                     # sh -c 'emporia wallet $1' _ backup: the words after the line are $0, $1, ...
                after = argv[idx + 2:] if len(argv) > idx + 1 else ()
                inner.place(v.text if v.spelled else None for v in after)
                for t in value.texts:
                    if stdin_text is not None and sw.WILD not in stdin_text:
                        fill = " ".join(stdin_text.split())
                        t = t.replace("$" + "(cat)", fill).replace(chr(96) + "cat" + chr(96), fill)      # the text the shell reads on its input fills a bare cat substitution
                    self.read(t, inner.copy(), depth + 1, "runner", False, stdin_text=stdin_text)
            else:
                call.kind = "unknown"
                self._unknown_words(call, scope, depth, data)
        elif mode == "unknown":
            call.kind = "unknown"
            if _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # sh -c or python -c of a substituted download or decoder: a text nobody can see, asked
            self._unknown(call, scope, depth, stdin_text, data)
        elif mode == "stdin" and stdin_text is None and self._opaque_feed:
            self.reading.flags.add("opaque")             # a decoder's or a download's output piped into a shell: a text nobody can see, asked
        elif mode == "stdin" and stdin_text is None and self._fed_files:
            call.attrs["fed_files"] = self._fed_files    # cat F | sh: F is run as sh F runs it
        elif mode == "stdin" and stdin_text is not None:
            if sw.WILD in stdin_text:
                self._embedded_text(stdin_text, scope, depth, "stdin", data)
            self.read(stdin_text, scope.copy(), depth + 1, "stdin", False)

    def _joined_line(self, words, scope: Scope, depth: int, data: bool) -> bool:
        """Read words a program joins with blanks and hands to a shell (eval, watch) as that line; False when a word is not known
        (each unknown word is then read for what it may run)."""
        if not all(v.known for v in words):
            for v in words:
                if not v.known:
                    self._embedded_value(v, scope, depth, "runner", data)
            return False
        product = [""]
        for v in words:
            product = [(p + " " + t).strip() for p in product for t in v.texts][:MAX_VARIANTS]
        for t in product[:MAX_CANDIDATES]:
            self.read(t, scope.copy(), depth + 1, "runner", False)
        return True

    def _eval(self, name: str, base: Call, scope: Scope, depth: int, data: bool, via: tuple) -> None:
        call = self._call(name, "shell", base.argv, base.pargv, base, via)
        self._emit(call)
        if not base.argv:
            return
        if all(v.known for v in base.argv):
            self._joined_line(base.argv, scope, depth, data)
        else:
            call.kind = "unknown"
            if _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # eval of what a decoder or a download prints: nobody can see the text, asked
            self._unknown_words(call, scope, depth, data)

    def _string_runner(self, name: str, base: Call, scope: Scope, depth: int, data: bool, via: tuple) -> None:
        argv = base.argv
        texts = structure(argv)
        call = self._call(name, "plain", argv, base.pargv, base, via)
        self._emit(call)
        flags = gp.STRING_RUNNERS[name]
        for i, t in enumerate(texts):
            clustered = t is not None and t.startswith("-") and not t.startswith("--") and len(t) > 2 and t.endswith("c") and "-c" in flags
            if (t in flags or clustered) and i + 1 < len(argv):                 # -c, or a cluster ending in it (script -qc 'cmd')
                value = argv[i + 1]
                if value.known:
                    for s in value.texts:
                        self.read(s, scope.copy(), depth + 1, "runner", False)
                else:
                    call.kind = "unknown"
                    self._unknown_words(call, scope, depth, data)
            elif t is not None and t.startswith("-c") and len(t) > 2 and name != "script":
                self.read(t[2:], scope.copy(), depth + 1, "runner", False)

    def _ssh(self, name: str, base: Call, scope: Scope, depth: int, data: bool, via: tuple) -> None:
        argv = base.argv
        texts = structure(argv)
        call = self._call(name, "plain", argv, base.pargv, base, via)
        self._emit(call)
        value_opts = frozenset("-b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w".split())
        i = 0
        while i < len(texts):
            t = texts[i]
            if t is None:
                call.kind = "unknown"
                self._unknown_words(call, scope, depth, data)
                return
            if t in value_opts:
                if t == "-o" and i + 1 < len(texts) and texts[i + 1] is not None:
                    key, option = (_re.split(r"[=\s]+", texts[i + 1], maxsplit=1) + [""])[:2]
                    if key.lower() in ("localcommand", "proxycommand") and option:
                        self.read(option, scope.copy(), depth + 1, "runner", False)
                i += 2
            elif t.startswith("-"):
                i += 1
            else:
                break
        rest = argv[i + 1:]
        if rest and all(v.known for v in rest):
            product = [""]
            for v in rest:
                product = [(p + " " + t).strip() for p in product for t in v.texts][:MAX_VARIANTS]
            for t in product:
                self.read(t, scope.copy(), depth + 1, "runner", False)
        elif rest:
            call.kind = "unknown"
            self._unknown_words(call, scope, depth, data)

    # -- git
    @staticmethod
    def _pager_shell(base: Call, scope: Scope) -> bool:
        """Whether a pager variable (GIT_PAGER, PAGER, GH_PAGER) names a shell here: what the program prints is then run by it."""
        for var in ("GIT_PAGER", "PAGER", "GH_PAGER"):
            vals = [base.env.get(var)]
            held = scope.consts.get(var)
            texts = [t for v in vals if v is not None and v.known for t in v.texts] + list(held or ())
            if any(fold(t.split(" ")[0]) in gp.SHELLS for t in texts if isinstance(t, str) and t):
                return True
        return False

    def _git(self, name: str, base: Call, scope: Scope, depth: int, stdin_text, data: bool, via: tuple) -> None:
        argv = base.argv
        texts = structure(argv)
        sub, sub_argv, given = gp.git_view(texts)
        kind = "plain"
        if sub in ("commit", "tag", "notes", "stash", "merge") and gp.git_message_ok(sub_argv) and not given_runs(given):
            kind = "data"
        call = self._call(name, kind, argv, base.pargv, base, via)
        call.attrs["sub"] = sub
        self._emit(call)
        if sub is None:
            call.kind = "unknown"
            self._unknown(call, scope, depth, stdin_text, data)
            return
        removed = _git_removes(sub, sub_argv, given)
        if removed is not None:
            # git clean -fdx, git stash -u: every untracked (or ignored) file below the folder goes, as by a removal of it
            words = (sw.spelled("-rf"), *(sw.spelled(w) if sw.WILD not in w else sw.unspelled(w) for w in removed))
            gone = Call("", "", words, words, {}, (), base.context, base.origin, depth, base.shown, tuple(scope.cwd))
            self._run("rm", gone, scope, depth, None, False, 0, via + (name,))
        strings: list[str] = []
        for k in range(0, len(given) - 1, 2):
            if given[k] == "-c" and given[k + 1] is not None:
                key, _, value = given[k + 1].partition("=")
                if _git_runs(key, value):
                    strings.append(value[1:] if value.startswith("!") else value)
        subs = sub_argv
        if sub == "config":
            plain = [t for t in subs if t is not None and not t.startswith("-")]
            if len(plain) >= 2 and _git_runs(plain[0], plain[1]):
                strings.append(plain[1][1:] if plain[1].startswith("!") else plain[1])
        elif sub in _GIT_RUNNER_SUBS:
            wanted = _GIT_RUNNER_SUBS[sub]
            if sub == "rebase":
                for i, t in enumerate(subs):
                    if t in ("-x", "--exec") and i + 1 < len(subs) and subs[i + 1] is not None:
                        strings.append(subs[i + 1])
                    elif t is not None and t.startswith("--exec="):
                        strings.append(t.partition("=")[2])
            elif subs and subs[0] in wanted:
                strings.append(" ".join(t or sw.WILD for t in subs[1:]))
        for i, t in enumerate(subs):
            if t == "-c" and i + 1 < len(subs) and subs[i + 1] is not None:                  # git clone -c core.fsmonitor=CMD
                key, _, value = subs[i + 1].partition("=")
                if _git_runs(key, value):
                    strings.append(value[1:] if value.startswith("!") else value)
        for t in subs:
            if t is None:
                continue
            for flag in ("--upload-pack=", "--receive-pack=", "--exec="):
                if t.startswith(flag):
                    strings.append(t[len(flag):])
            if t.startswith("ext::"):
                strings.append(_ext_command(t[5:]))
        for i, t in enumerate(subs):
            if t in ("--upload-pack", "--receive-pack", "-u") and i + 1 < len(subs) and subs[i + 1] is not None and sub in ("clone", "fetch", "pull", "push", "ls-remote"):
                strings.append(subs[i + 1])
            if sub == "grep" and t is not None:          # git grep -O CMD / --open-files-in-pager=CMD runs CMD on the files it finds
                if t.startswith("--open-files-in-pager="):
                    strings.append(t.partition("=")[2])
                elif t.startswith("-O") and not t.startswith("--"):
                    strings.append(t[2:])
        if self._pager_shell(base, scope) and sub not in ("commit", "tag", "notes", "stash", "merge", "config"):
            strings.append(" ".join(t.replace("=", " ") for t in texts if t is not None))       # the pager is a shell: the output of git is the script it reads
        for s in strings:
            self.read(s, scope.copy(), depth + 1, "runner", False)
        if any(t is None for t in texts):
            call.flags.add("unspelled")

    def _env_strings(self, env: dict, depth: int, scope: Scope, origin: str, data: bool) -> None:
        """An environment assignment that names a program or a command line the next command runs."""
        for k, v in env.items():
            if k in _GIT_ENV_STRINGS or k.startswith("GIT_CONFIG_VALUE_"):
                if v.known:
                    for t in v.texts:
                        self.read(t[1:] if t.startswith("!") else t, scope.copy(), depth + 1, "runner", False)
                else:
                    self._embedded_value(v, scope, depth, "runner", data)

    # -- python
    def _python(self, name: str, base: Call, scope: Scope, depth: int, stdin_text, data: bool, via: tuple) -> None:
        argv = base.argv
        mode, idx = gp.python_args(structure(base.pargv))
        call = self._call(name, "python", argv, base.pargv, base, via)
        call.attrs["mode"] = mode
        call.attrs["idx"] = idx
        self._emit(call)
        if stdin_text is not None and mode != "stdin" and sw.WILD not in stdin_text:
            self._path_tokens(stdin_text, scope, depth)         # a path fed to code on its input (code that reads stdin and removes what it reads)
        if mode == "c":
            value = argv[idx]
            if not value.known and idx < len(base.pargv) and base.pargv[idx].known:
                value = base.pargv[idx]                  # python3 -c "open('$HOME/.bashrc','a')": the code as the shell hands it, homes known
            if not value.known and _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # python -c of a substituted decoder: a text nobody can see, asked
            self._python_code(value, call, scope, depth, data)
        elif mode == "c-glued":
            self._python_code(sw.spelled(gp.glued_value(structure(argv)[idx] or "")), call, scope, depth, data)
        elif mode in ("m", "m-glued"):
            value = argv[idx] if mode == "m" else sw.spelled(gp.glued_value(structure(argv)[idx] or ""))
            texts = value.texts if value.known else ()
            call.attrs["module"] = texts[0] if texts else ""
            for module in texts:
                program = _module_program(module)
                if program:
                    rest, prest = argv[idx + 1:], base.pargv[idx + 1:]
                    inner = Call(program, "plain", rest, prest, base.env, base.redirs, base.context, base.origin, base.depth,
                                 base.shown, base.cwd, via + (name, "-m"))
                    self._emit(inner)
            if not value.known:
                call.kind = "unknown"
                self._unknown_words(call, scope, depth, data)
        elif mode == "file":
            word = structure(argv)[idx]
            program = _script_program(word or "")
            call.attrs["file"] = word
            if program:
                rest, prest = argv[idx + 1:], base.pargv[idx + 1:]
                self._emit(Call(program, "plain", rest, prest, base.env, base.redirs, base.context, base.origin, base.depth,
                                base.shown, base.cwd, via + (name,)))
        elif mode == "stdin" and stdin_text is not None:
            self._python_code(sw.spelled(stdin_text) if sw.WILD not in stdin_text else sw.unspelled(stdin_text), call, scope, depth, data)
        elif mode == "stdin" and self._opaque_feed:
            self.reading.flags.add("opaque")             # code piped in that nobody can see (python3 -c 'print(...)' | python3), asked
        elif mode == "stdin" and self._fed_files:
            call.attrs["fed_files"] = self._fed_files    # cat F | python3: F is run as python3 F runs it
        elif mode == "unknown":
            call.kind = "unknown"
            if _opaque_source(base.shown):
                self.reading.flags.add("opaque")         # sh -c or python -c of a substituted download or decoder: a text nobody can see, asked
            self._unknown(call, scope, depth, stdin_text, data)

    def python_hook(self, code: str, depth: int, scope: Scope, origin: str, data: bool) -> bool:
        """Read Python code: its runner calls become calls (a shell string is read again as shell, an argv is a command, exec
        is Python again); the facts go to Reading.python. False when the code does not parse (the caller scans it as text)."""
        if depth > sa.MAX_NESTED or not self.budget.charge(len(code)):
            self.reading.flags.add("nested" if depth > sa.MAX_NESTED else "total")
            return True
        sw.spend(1 + PYTHON_STEPS * len(code))
        result = py_read.read(code, self.homes)
        self.reading.python.append(result)
        self.reading.flags |= {f"py-{f}" for f in result.flags}
        if not result.parsed:
            if origin == "python" and not data:
                self._path_tokens(code, scope, depth)
            return False
        for r in result.runners:
            if r.kind == "shell" and r.text is not None:
                self.read(r.text, scope.copy(), depth + 1, "python", False)
            elif r.kind == "argv" and r.argv:
                values = tuple(sw.spelled(a) if sw.WILD not in a else sw.unspelled(a) for a in r.argv)
                head = values[0]
                rest = values[1:]
                base = Call("", "", rest, rest, {}, (), self.context, "python", depth, "", tuple(scope.cwd))
                if head.known:
                    for t in head.texts:
                        self._run(fold(t), base, scope, depth, None, False, 0, ())
                else:
                    call = Call("", "unknown", rest, rest, {}, (), self.context, "python", depth, "", tuple(scope.cwd))
                    call.pattern = head.patterns[0]
                    self._emit(call)
                    self._unknown(call, scope, depth, None, False)
            elif r.kind == "python" and r.text is not None:
                if not self.python_hook(r.text, depth + 1, scope, "python", False):
                    self._embedded_text(r.text, scope, depth, "python", data)
            elif r.kind == "module" and r.text:
                call = Call("", "plain", (sw.spelled(r.text),), (sw.spelled(r.text),), {}, (), self.context, "python", depth, "", ())
                call.attrs["module_call"] = r.text
                self._emit(call)
        if result.unknown_runner:
            before = len(self.reading.calls)
            for text in result.strings:
                self._embedded_text(text, scope, depth, "python", data)
            for c in self.reading.calls[before:]:
                c.flags.add("fallback")
        return True

    def _path_tokens(self, code: str, scope: Scope, depth: int) -> None:
        """Code that does not parse as Python runs as nothing, but a reader that differs from the interpreter must not be the way
        past a path: the path-like tokens of the text (runs of characters with a slash, or a leading tilde) are one call's words."""
        home = (self.homes or {}).get("HOME") or ""
        tilde = lambda t: (home + t[1:]) if home and (t == "~" or t.startswith("~/")) else t      # ~/x as the shell reads it
        words = tuple(sw.spelled(tilde(t)) for t in _TOKEN_END.split(code) if t.strip("/") and ("/" in t or t.startswith("~")))[:64]
        if words:
            self._emit(Call("", "plain", words, words, {}, (), self.context, "python", depth + 1, code[:300], tuple(scope.cwd)))

    def _python_code(self, value: sw.Value, call: Call, scope: Scope, depth: int, data: bool) -> None:
        if value.known:
            for code in value.texts:
                call.attrs.setdefault("code", []).append(code)
                if not self.python_hook(code, depth + 1, scope, "python", data):
                    self._embedded_text(code, scope, depth, "python", data)
        else:
            call.kind = "unknown"
            self._unknown_words(call, scope, depth, data)

    # -- unknown programs and the embedded scan
    def _unknown(self, call: Call, scope: Scope, depth: int, stdin_text: str | None, data: bool) -> None:
        """An unknown program: every suffix that starts with a protected name is a call, every word is scanned, and the path-like
        tokens of a word that holds a command line (perl -e 'exec q(cat PATH)') are one call's words."""
        sw.spend(1 + WORD_STEPS * len(call.argv))
        if call.program and " " in call.program:                 # a command word that is no name (BASH_FUNC_x%%=() { ...; })
            self._embedded_text(call.program, scope, depth, "embedded", data, call)
            self._path_tokens(call.program, scope, depth)
        for v in call.argv:
            for t in v.texts + v.patterns:
                if len(t) > 3 and (" " in t or "'" in t or '"' in t):
                    self._path_tokens(t, scope, depth)
        for i, v in enumerate(call.argv):
            if v.known:
                for t in v.texts:
                    if t and _is_folder(t):
                        continue
                    if t and _is_protected_word(t):
                        stop = _next_protected(call.argv, i + 1)
                        rest, prest = call.argv[i + 1:stop], call.pargv[i + 1:stop]
                        suffix = Call(fold(t), "plain", rest, prest, call.env, call.redirs, call.context, "suffix", call.depth,
                                      call.shown, call.cwd, call.via + (call.program or "?",))
                        self._emit(suffix)
                    else:
                        self._embedded_text(t, scope, depth, "embedded", data, call)
                        decoded = sw.escapes(t)[0] if "\\" in t else t
                        if decoded != t:         # screen -X stuff 'cmd\n', expect: a program that types its text turns escapes into keys
                            self._embedded_text(decoded, scope, depth, "embedded", data, call)
                            self._path_tokens(decoded, scope, depth)
            else:
                self._embedded_value(v, scope, depth, "embedded", data, call)
        if stdin_text is not None and sw.WILD not in stdin_text:
            self._embedded_text(stdin_text, scope, depth, "stdin", data, call)
            self._path_tokens(stdin_text, scope, depth)                 # make -f - with a typed recipe that names a path
            if "import" in stdin_text and call.program == "":
                self.python_hook(stdin_text, depth + 1, scope, "stdin", False)       # $PY <<EOF ... EOF: an interpreter the guard cannot name may be Python

    def _unknown_words(self, call: Call, scope: Scope, depth: int, data: bool) -> None:
        sw.spend(1 + WORD_STEPS * len(call.argv))
        for v in call.argv:
            if v.known:
                for t in v.texts:
                    self._embedded_text(t, scope, depth, "embedded", data, call)
            else:
                self._embedded_value(v, scope, depth, "embedded", data, call)

    def _embedded_value(self, value: sw.Value, scope: Scope, depth: int, origin: str, data: bool, parent: Call | None = None) -> None:
        for pattern in value.patterns:
            self._embedded_text(pattern, scope, depth, origin, data, parent)

    def _embedded_text(self, text: str, scope: Scope, depth: int, origin: str, data: bool, parent: Call | None = None) -> None:
        """Each place a protected program name stands as a token in text is a candidate: the text from there is read as a
        command (bounded: a candidate that reaches its bound is a call flagged bound, which the rules ask about)."""
        if not any(name in text for name in gp.PROTECTED):
            return
        found: list[tuple[int, str]] = []
        for name in gp.PROTECTED:
            pos = 0
            while True:
                i = text.find(name, pos)
                if i < 0:
                    break
                pos = i + len(name)
                if _token_at(text, i, name):
                    found.append((i, name))
                    if len(found) > MAX_CANDIDATES:
                        break
            if len(found) > MAX_CANDIDATES:
                break
        found.sort()
        if self.candidates + len(found) > MAX_CANDIDATES:
            self.reading.flags.add("candidates")
            found = found[:max(0, MAX_CANDIDATES - self.candidates)]
        self.candidates += len(found)
        for i, name in found:
            segment, bound = _segment(text, i)
            sw.spend(1 + len(segment) // 8)
            if i and text[i - 1] in ",/|#@:!%" and text[i - 1] in segment and _SED_SUBST.search(text[max(0, i - 200):i]):
                segment = segment[:segment.index(text[i - 1])]          # s/x/emporia rounds on/e: the delimiter that opened it closes it
            self._read_candidate(segment, bound, name, scope, depth, origin, parent)

    def _read_candidate(self, segment: str, bound: bool, name: str, scope: Scope, depth: int, origin: str, parent: Call | None) -> None:
        sub_budget = sa.Budget()
        sub_budget.chars = self.budget.chars
        if not self.budget.charge(len(segment)):
            return
        tree = sa.parse(segment, sub_budget, depth + 1, self.comments_run)
        cmds = [c for p in tree.script.items for c in p.cmds if isinstance(c, sa.Simple) and c.words]
        if not cmds:
            return
        cmd = cmds[0]
        argv = tuple(sw.resolve(w, scope.consts) for w in cmd.words[1:])
        pargv = tuple(sw.resolve(w, scope.consts, self.homes, True) for w in cmd.words[1:])
        call = Call(name, "plain", argv, pargv, {}, (), self.context, origin, depth + 1, segment[:300],
                    parent.cwd if parent else tuple(scope.cwd), parent.via if parent else ())
        if bound:
            call.flags.add("bound")
        self._emit(call)

    # -- stdin text
    def _output_text(self, cmd: sa.Simple, scope: Scope) -> str | None:
        """What a data command prints, as text (WILD for what the text does not spell): the feed of the next command of a pipeline."""
        if not cmd.words:
            return None
        head = sw.resolve(cmd.words[0], scope.consts)
        if not head.spelled:
            return None
        name = fold(head.text)
        args = [sw.resolve(w, scope.consts) for w in cmd.words[1:]]
        if name == "echo":
            flags, rest = [], list(args)
            while rest and rest[0].spelled and rest[0].text in gp.DATA_OPTIONS["echo"]:
                flags.append(rest.pop(0).text)
            body = " ".join(a.text if a.spelled else (a.patterns[0] if a.patterns else sw.WILD) for a in rest)
            if any("e" in f for f in flags):
                body, _ = sw.escapes(body)
            return body + ("" if any("n" in f for f in flags) else "\n")
        if name == "printf" and args:
            vals = [a.text if a.spelled else None for a in args]
            text, _ = sw.printf_text(vals[0] or sw.WILD, vals[1:])
            return text
        if name == "find":                   # a listing prints the files it picks, one per line (a find that runs -exec prints its command's)
            whole = (head,) + tuple(args)
            if any(v.spelled and v.text in ("-exec", "-execdir", "-ok", "-okdir") for v in whole):
                return None
            whole = (head,) + tuple(sw.resolve(w, scope.consts, self.homes, True) for w in cmd.words[1:])      # with the known homes
            found = _found_in(whole, tuple(scope.cwd), self.homes)
            return "\n".join(found.patterns + tuple(s.text for s in _found_samples(found))) + "\n"
        if name == "ls":                     # a listing of files prints their names (of a folder, names under it)
            shown = []
            for w in cmd.words[1:]:
                v = sw.resolve(w, scope.consts, self.homes, True)
                shown += [t for t in (v.texts or v.patterns)[:1] if not t.startswith("-")]
            return ("\n".join(shown) + "\n") if shown else None
        if name == "cat":
            for r in cmd.redirs:
                if r.here is not None:
                    return self._redirect(r, scope).text
        return None


def _ext_command(text: str) -> str:
    """The command line of a git 'ext::' remote: it splits on blanks, and '% ' is a blank inside one word ('%s' is the remote's name)."""
    words = [w.replace("% ", " ") for w in _re.split(r"(?<!%) ", text)]
    return " ".join("'" + w.replace("'", "'\\''") + "'" if (" " in w) else w for w in words)


def _is_folder(word: str) -> bool:
    """A path word that is a folder here ('/opt/hermes', the install folder) is where something is, not the program of that name."""
    try:
        return "/" in word and "*" not in word and os.path.isdir(os.path.expanduser(word))
    except (OSError, ValueError):
        return False


def _assign_name(word: sa.Word) -> str:
    head = word.parts[0] if word.parts else None
    if head is None or head[0] != "T" or "=" not in head[1]:
        return ""
    return head[1].split("=", 1)[0].rstrip("+").split("[", 1)[0]


def _expand_body(parts: list, consts: dict) -> str:
    """A here-document body as text: the parts of an unquoted one, an unknown piece as WILD."""
    out = []
    for p in parts:
        if p[0] in ("T", "Q"):
            out.append(p[1])
        elif p[0] == "V" and not p[3] and p[1] in consts and len(consts[p[1]]) == 1:
            out.append(consts[p[1]][0])
        else:
            out.append(sw.WILD)
    return "".join(out)


def _alias_words(value: str) -> list[str]:
    try:
        return sa.posix_split(value)
    except ValueError:
        return []


def _short_flag(word: str | None, letters: str) -> bool:
    """Whether a word is a cluster of short options with one of the letters (-fdx)."""
    return word is not None and word.startswith("-") and not word.startswith("--") and any(c in word[1:] for c in letters)


def _git_removes(sub: str | None, sub_argv: list, given: list) -> list[str] | None:
    """The folders or files whose untracked content a git command removes: git clean that is no dry run, and git stash
    with -u / -a (the untracked files leave the tree). Its path words, else the folder it runs in (-C DIR, else the current folder); an
    unspelled word is WILD. None for any other command."""
    if sub == "clean":
        if any(t == "--dry-run" or _short_flag(t, "n") for t in sub_argv):
            return None
    elif sub == "stash":
        first = next((t for t in sub_argv if t is None or not t.startswith("-")), "push")
        if first not in ("push", "save") or not any(t in ("--include-untracked", "--all") or _short_flag(t, "ua") for t in sub_argv):
            return None
    else:
        return None
    paths: list[str] = []
    rest, skip = False, sub == "stash"                     # (stash: path words stand only after --)
    for i, t in enumerate(sub_argv):
        if t == "--" and not rest:
            rest, skip = True, False
        elif t is None:
            paths.append(sw.WILD)
        elif rest or not (t.startswith("-") or skip or (i and sub_argv[i - 1] in ("-e", "--exclude", "-m", "--message"))):
            paths.append(t)
    folders = [given[k + 1] for k in range(0, len(given) - 1, 2) if given[k] == "-C"]
    folder = folders[-1] if folders else "."
    if folder is None:
        return [sw.WILD]
    if not paths:
        return [folder]
    return [p if p.startswith("/") or not folders or sw.WILD in p else folder.rstrip("/") + "/" + p for p in paths]


def _git_runs(key: str, value: str) -> bool:
    """Whether a git config key's value is a command line git runs."""
    k = key.lower()
    if k.startswith("alias."):
        return value.startswith("!")
    return k.endswith(_GIT_RUN_KEYS) or k in ("core.pager", "core.editor", "sequence.editor") or k.startswith("pager.")


def given_runs(given: list) -> bool:
    """Whether git's global -c KEY=VALUE options hold a runner key (such a call is no data statement)."""
    for k in range(0, len(given) - 1, 2):
        if given[k] == "-c" and given[k + 1] is not None and _git_runs(given[k + 1].partition("=")[0], given[k + 1].partition("=")[2]):
            return True
    return False


def _next_protected(argv, start: int) -> int:
    """Where the next protected program name stands in an argv (that word starts its own suffix call), else its end."""
    for j in range(start, len(argv)):
        v = argv[j]
        if v.known and any(t and _is_protected_word(t) for t in v.texts):
            return j
    return len(argv)


def _is_protected_word(word: str) -> bool:
    """A word that is a protected program's name or a path to it (a URL is not)."""
    if "://" in word:
        return False
    return fold(word) in gp.PROTECTED and (word.rstrip("/") == fold(word) or "/" in word) and word.lower().rstrip("/").rsplit("/", 1)[-1] == fold(word)


_BEFORE_OK = " \t\n'\"=;|&(<>!/,:[" + sa.TICK + "{"
_AFTER_OK = " \t\n'\";|&)<>}" + sa.TICK


def _token_at(text: str, i: int, name: str) -> bool:
    """Whether name at text[i] stands as a token: a blank, a quote, a separator or a path slash before it (not a longer name:
    my-emporia, .emporia), and the end, a blank, a quote or a separator after it (not emporia[dev], emporia.cli, emporia-mcp)."""
    before = text[i - 1] if i else " "
    end = i + len(name)
    after = text[end] if end < len(text) else " "
    return before in _BEFORE_OK and after in _AFTER_OK


def _segment(text: str, start: int) -> tuple[str, bool]:
    """The text from a candidate to the end of its statement (a separator, a backquote, an unbalanced closing parenthesis or an
    unmatched quote), at most MAX_CANDIDATE_WORDS words: (the segment, whether the bound cut it short before the statement
    ended). A quote that closes within QUOTE_LOOK characters is skipped as one unit."""
    n = len(text)
    i = start
    words = 0
    in_word = False
    depth = 0
    while i < n:
        c = text[i]
        if c in _CUT:
            return text[start:i], False
        if c in "'\"":
            end = text.find(c, i + 1, i + 1 + QUOTE_LOOK)
            if end < 0:
                return text[start:i], False
            if not in_word:
                in_word = True
                words += 1
            i = end + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return text[start:i], False
            depth -= 1
        if c in " \t":
            in_word = False
        elif not in_word:
            in_word = True
            words += 1
            if words > MAX_CANDIDATE_WORDS:
                return text[start:i], True
        i += 1
    return text[start:i], False


def _module_program(module: str) -> str:
    """The CLI a python -m MODULE is: emporia (also emporia.cli, emporia.__main__), hermes (hermes_cli.main)."""
    m = module.lower()
    if m in ("emporia", "emporia.cli", "emporia.__main__", "emporia.cli.__main__"):
        return "emporia"
    if m in ("hermes_cli", "hermes_cli.main", "hermes"):
        return "hermes"
    return ""


def _script_program(path: str) -> str:
    """The CLI a python script path is (.../emporia/cli.py, .../hermes_cli/main.py)."""
    p = path.replace("\\", "/").lower()
    if p.endswith(("emporia/cli.py", "emporia/__main__.py")) or "/emporia/cli/" in p or p.startswith("emporia/cli/"):
        return "emporia"
    if p.endswith(("hermes_cli/main.py", "/hermes", "/hermes.py")) or p in ("hermes", "hermes.py"):
        return "hermes"
    return ""


def read_python(code: str, *, context: str = RUN, homes: dict | None = None, budget: sa.Budget | None = None) -> Reading:
    """The calls of Python code (an execute_code text): runner calls become calls; code that does not parse is scanned as text."""
    resolver = Resolver(homes, context, budget)
    try:
        if len(code) > sa.MAX_TEXT:
            resolver.reading.flags.add("text")
        elif not resolver.python_hook(code, 0, resolver.scope(), "text", False):
            resolver._embedded_text(code, resolver.scope(), 0, "text", False)
    except RecursionError:
        resolver.reading.flags.add("depth")
    resolver.reading.flags |= resolver.budget.flags
    return resolver.reading


def read_scan(text: str, *, context: str = RUN, homes: dict | None = None, budget: sa.Budget | None = None,
              paths: bool = False) -> Reading:
    """The calls found by the embedded scan alone, over a text that is no shell script (a config that holds command lines, an instruction
    file): each protected program name in it is a candidate, read as the statement it starts. paths: the text's path-like tokens are
    one call's words too (a unit's ExecStart=cat PATH runs a program the scan does not name)."""
    resolver = Resolver(homes, context, budget)
    try:
        if len(text) > sa.MAX_TEXT:
            resolver.reading.flags.add("text")
        elif resolver.budget.charge(len(text)):
            resolver._embedded_text(text, resolver.scope(), 0, "embedded", False)
            if paths:
                resolver._path_tokens(text, resolver.scope(), 0)
        else:
            resolver.reading.flags.add("total")
    except RecursionError:
        resolver.reading.flags.add("depth")
    resolver.reading.flags |= resolver.budget.flags
    return resolver.reading


def read(text: str, *, context: str = RUN, homes: dict | None = None, budget: sa.Budget | None = None,
         origin: str = "text", data: bool = False, stdin_text: str | None = None) -> Reading:
    """The calls of a shell text. context LIVE: the shell may hold bindings from earlier input, and a comment is a statement."""
    resolver = Resolver(homes, context, budget)
    try:
        resolver.read(text, None, 0, origin, data, stdin_text)
    except RecursionError:
        resolver.reading.flags.add("depth")
    resolver.reading.flags |= resolver.budget.flags
    return resolver.reading
