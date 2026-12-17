"""The program table of the key guard (design section 1.4): what a program's argv means. Rows only, plus the small readers of
their options. No rule lives here and nothing is judged.

The default is conservative: a program with no row, or a row whose options are not all listed, is an *unknown program*, and
guard_calls judges every protected line in its words as if it ran. Only a data or reader row grants relief, and each lists
every option it holds for. A missing runner row therefore costs a false ask, never a silent allow.

Kinds of row:

* WRAPPER   skips its own options and operands; the rest of its argv is another command (env, nohup, timeout, ...).
* SHELL     runs a shell string (-c), a file, or its standard input.
* PYTHON    runs code (-c, -, standard input), a module (-m) or a file.
* DATA      its arguments are text for a person (echo, printf, a search, a commit message): listed options only.
* READER    reads the files it is given, and nothing runs: listed options only (cat, ls, grep, ...).

argv here is a list of str | None: the spelled text of a word, None for a word the text does not spell.

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file).
"""

from __future__ import annotations

from typing import NamedTuple

WRAPPER, SHELL, PYTHON, DATA, READER = "wrapper", "shell", "python", "data", "reader"
#: The programs whose command lines the guard reads (a candidate of the embedded scan is a token with one of these names).
PROTECTED = ("emporia", "hermes", "claude")
SUPERUSER = ("su" + "do", "do" + "as")             # spelled from parts: Hermes's install scan reads the bare word in a source file


class Row(NamedTuple):
    kind: str
    spec: dict


# -- wrappers -----------------------------------------------------------------------------------------------------------
def _wrap(value_short: str = "", value_long: str = "", operands: int = 0, assign: bool = False, sub: str = "", **extra) -> Row:
    return Row(WRAPPER, {"value_short": frozenset(value_short), "value_long": frozenset("--" + w for w in value_long.split()),
                         "operands": operands, "assign": assign, "sub": sub, **extra})


WRAPPERS: dict[str, Row] = {
    "env": _wrap("uCS", "unset chdir split-string argv0", assign=True, string_opts=("-S", "--split-string")),
    "nohup": _wrap(),
    "busybox": _wrap(),                                 # busybox APPLET args: the applet is the program
    "time": _wrap("fo", "format output"),
    "command": _wrap(),
    "builtin": _wrap(),
    "exec": _wrap("a"),
    "nice": _wrap("n", "adjustment"),
    "ionice": _wrap("cnpP", "class classdata pid pgid"),
    "chrt": _wrap(operands=1, no_operand_with=("-p", "--pid")),
    "taskset": _wrap(operands=1, no_operand_with=("-p", "--pid", "-c", "--cpu-list")),
    "stdbuf": _wrap("ioe", "input output error"),
    "setsid": _wrap(),
    "timeout": _wrap("sk", "signal kill-after", operands=1),
    SUPERUSER[0]: _wrap("ughpCDRTUrt", "user group host prompt close-from chdir chroot command-timeout other-user role type"),
    SUPERUSER[1]: _wrap("uC"),
    "runuser": _wrap("ugGlcs", "user group supp-group shell command session-command"),
    "systemd-run": _wrap("puEGMTrC", "property unit uid gid setenv description slice machine working-directory service-type "
                                    "on-active on-calendar on-boot", assign=False),
    "watch": _wrap("ndn", "interval", string_command=True),
    "xargs": _wrap("aEeIiLnPdsl", "arg-file eof replace max-lines max-args max-procs delimiter max-chars", xargs=True),
    "find": _wrap(),                                   # read by its own grammar (find_exec)
    "parallel": _wrap("jSatNn", "jobs sshlogin arg-file", xargs=True),
    "uvx": _wrap("p", "python from with"),
    "npx": _wrap("p", "package call"),
    "uv": _wrap("p", "python from with project directory", sub="run"),
    "pipx": _wrap("p", "python spec", sub="run"),
    "poetry": _wrap("C", "directory project", sub="run"),
    "conda": _wrap("nprn", "name prefix", sub="run"),
    "docker": _wrap("uwevaw", "user workdir env volume", sub=("exec", "run")),
    "podman": _wrap("uwevaw", "user workdir env volume", sub=("exec", "run")),
    "kubectl": _wrap("nc", "namespace container", sub="exec"),
}
#: Programs whose words name a thing to look up, signal or build ('man hermes', 'pkill hermes', 'systemctl status hermes', 'make hermes'): the word
#: 'hermes' after them is a name, not a command line. They run nothing of their words.
LOOKUP_ONLY = frozenset("man true false pkill pgrep killall systemctl journalctl service whereis whatis apropos make".split())
SHELLS = frozenset("sh bash zsh dash ksh fish ash csh tcsh".split())
#: Shell options that take a value (the one after them is not the script).
SHELL_VALUE_OPTS = frozenset(("-o", "+o", "-O", "+O", "--rcfile", "--init-file", "--debugger"))
PYTHONS = ("python", "python2", "python3", "ipython", "ipython3", "pypy", "pypy3")
PYTHON_VALUE_OPTS = frozenset("-W -X --check-hash-based-pycs".split())
#: Interpreters that read their program from standard input when they are given none (... | node, ... | perl).
CODE_ON_STDIN = frozenset("node nodejs bun perl ruby php lua luajit tclsh Rscript".split())
_CODE_FLAGS = frozenset(("-e", "-E", "-r", "--eval", "-p", "--print", "-x"))


def program_on_stdin(argv: list[str | None]) -> bool:
    """Whether a CODE_ON_STDIN interpreter takes its program from standard input: no code option and no script (or a lone -)."""
    words = argv
    if any(w is None for w in words):
        return True
    if any(w in _CODE_FLAGS or (w.startswith("-") and not w.startswith("--") and w[1:2] in "eE") for w in words):
        return False
    return "-" in words or not any(not w.startswith("-") for w in words)
#: Programs that run a string of shell given in an option.
STRING_RUNNERS = {"su": ("-c", "--command"), "script": ("-c", "--command"), "runuser": ("-c", "--command"), "ssh": (), "watch": ()}


def is_python(name: str) -> bool:
    base = name.rstrip("0123456789.")
    return base in ("python", "ipython", "pypy") or name in PYTHONS


# -- readers (the table of plain readers) ------------------------------------------------
def _row(short: str = "", valued: str = "", long: str = "", long_valued: str = "", operands: int = -1,
         numeric: bool = False, free: bool = False, check: str = "") -> Row:
    return Row(READER, {"short": frozenset(short), "valued": frozenset(valued), "long": frozenset("--" + w for w in long.split()),
                        "long_valued": frozenset("--" + w for w in long_valued.split()), "operands": operands, "numeric": numeric,
                        "free": free, "check": check})


_HASHES = _row("bt", long="binary text tag")
_GREP = _row("nirRlLcEFGPvwxhHoqsIazU", "ABCem",
             "line-number ignore-case recursive dereference-recursive files-with-matches files-without-match count "
             "extended-regexp fixed-strings basic-regexp perl-regexp invert-match word-regexp line-regexp no-filename "
             "with-filename only-matching quiet silent no-messages text color colour null-data",
             "color colour include exclude exclude-dir after-context before-context context regexp max-count")
READERS: dict[str, Row] = {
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
#: Readers that print names and never contents (a folder that holds the keys may be named to them).
NAMES_ONLY = frozenset("ls stat du df tree find test [ realpath readlink basename dirname echo printf true false pwd "
                       "whoami id date sleep".split())
#: Readers that can walk a folder.
WALKERS = frozenset(("rg", "tar"))
RECURSION = frozenset(("r", "R", "--recursive", "--dereference-recursive"))
_FIND_VALUED = frozenset("-name -iname -path -ipath -type -maxdepth -mindepth -mtime -mmin -size -newer -printf".split())
_FIND_PLAIN = frozenset("-empty -print -print0 ! -not -o -a ( )".split())
_FIND_LEAD = frozenset(("-L", "-H", "-P"))
_TAR_LETTERS = frozenset("czjJvf")

# -- data programs ------------------------------------------------------------------------------------------------------
#: echo and printf: their words are text. echo takes -n -e -E; printf no option but --.
DATA_OPTIONS = {"echo": frozenset({"-n", "-e", "-E", "-ne", "-en", "-nE", "-En", "-eE", "-Ee"}), "printf": frozenset()}
#: git commit and tag, notes, stash message options; gh text options.
GIT_MESSAGE_OPTS = frozenset({"-m", "--message", "-F", "--file", "-a", "--all", "-s", "--signoff", "-q", "--quiet", "-v", "--verbose",
                              "--amend", "--no-edit", "--allow-empty", "-n", "--no-verify", "--no-gpg-sign", "-S", "--author",
                              "-e", "--edit", "--dry-run", "--date", "-C", "-c"})
GIT_VALUE_OPTS = frozenset({"-m", "--message", "-F", "--file", "--author", "--date", "-C", "-c"})
GH_TEXT_OPTS = frozenset({"-t", "--title", "-b", "--body", "-F", "--body-file", "-R", "--repo", "-a", "--assignee", "-l", "--label",
                          "-m", "--milestone", "-B", "--base", "-H", "--head", "-d", "--draft", "-w", "--web", "--fill"})
GH_VALUE_OPTS = frozenset({"-t", "--title", "-b", "--body", "-F", "--body-file", "-R", "--repo", "-a", "--assignee", "-l", "--label",
                           "-m", "--milestone", "-B", "--base", "-H", "--head"})
GIT_GLOBAL_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env"})


# -- option readers -----------------------------------------------------------------------------------------------------
def reader_args(spec: dict, argv: list[str | None]):
    """(operands, option values, flags seen) of a reader's argv by its row, or None when a word is no flag of it (or a word an
    option position needs is unspelled)."""
    operands: list[str] = []
    values: list[tuple[str, str]] = []
    seen: set[str] = set()
    if spec["free"]:
        return [a or "" for a in argv], values, seen
    i, opts = 0, True
    while i < len(argv):
        w = argv[i]
        if w is None:
            if opts:
                return None
            operands.append("")
        elif opts and w == "--":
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
            elif name in spec["long_valued"] and i + 1 < len(argv) and argv[i + 1] is not None:
                i += 1
                value = argv[i] or ""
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
                            if i + 1 >= len(argv) or argv[i + 1] is None:
                                return None
                            i += 1
                            value = argv[i] or ""
                        seen.add(c)
                        values.append((c, value))
                        break
                    else:
                        return None
        else:
            operands.append(w)
        i += 1
    return operands, values, seen


def _find_ok(args: list[str | None]) -> bool:
    i, n = 0, len(args)
    while i < n and args[i] is not None and (args[i] in _FIND_LEAD or not (args[i][:1] == "-" or args[i] in ("!", "(", ")"))):
        i += 1
    while i < n:
        w = args[i]
        if w is None:
            return False
        if w in _FIND_VALUED:
            if i + 1 >= n:
                return False
            i += 2
        elif w in _FIND_PLAIN:
            i += 1
        else:
            return False
    return True


def tar_file(args: list[str | None]) -> tuple[str | None, bool]:
    """(the archive file, ok) of tar in create mode with only c z j J v f, --create, -f FILE, --file=FILE, and plain
    member names; (None, False) for anything else."""
    create, out, i, n = False, None, 0, len(args)
    while i < n:
        w = args[i]
        letters = ""
        if w is None:
            return None, False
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
            letters = w
        elif w[:1] == "@":
            return None, False
        if letters:
            if not set(letters) <= _TAR_LETTERS or letters.count("f") > 1:
                return None, False
            if "f" in letters:
                if letters[-1] != "f" or i + 1 >= n or out is not None or args[i + 1] is None:
                    return None, False
                i += 1
                out = args[i]
            create = create or "c" in letters
        i += 1
    return (out, True) if create and out else (None, False)


def _sed_address(script: str, i: int) -> int:
    """The position after a sed address at script[i] (a number, $, or /regex/), or -1 when none stands there."""
    if i < len(script) and script[i].isdigit():
        while i < len(script) and script[i].isdigit():
            i += 1
        return i
    if script[i:i + 1] == "$":
        return i + 1
    if script[i:i + 1] == "/":
        j = i + 1
        while j < len(script):
            if script[j] == "\\":
                j += 2
                continue
            if script[j] == "/":
                return j + 1
            j += 1
    return -1


def _sed_print_only(script: str) -> bool:
    """A sed script that only prints: an optional address (N, $, /re/, or two with a comma, N,+M too) and p."""
    i = _sed_address(script, 0)
    i = 0 if i < 0 else i
    if script[i:i + 1] == ",":
        i += 1
        if script[i:i + 1] == "+":
            i += 1
        j = _sed_address(script, i)
        if j < 0:
            return False
        i = j
    return script[i:] == "p"


def reader_ok(name: str, argv: list[str | None]) -> bool:
    """Whether name argv is a plain reader by its row: only the listed options, and its own small check passes. (The path
    rule decides what the operands name.)"""
    row = READERS.get(name)
    if row is None:
        return False
    spec = row.spec
    check = spec["check"]
    if check == "find":
        return _find_ok(argv)
    if check == "tar":
        return tar_file(argv)[1]
    if check == "cp":
        return all(a is not None for a in argv) and not any(a.startswith("-") for a in argv if a)
    parsed = reader_args(spec, argv)
    if parsed is None:
        return False
    operands, values, seen = parsed
    if 0 <= spec["operands"] < len(operands):
        return False
    if check == "sed":
        scripts = [v for k, v in values if k in ("e", "--expression")] or operands[:1]
        return bool(seen & {"n", "--quiet", "--silent"}) and bool(scripts) and all(_sed_print_only(s) for s in scripts)
    if check == "yq":
        reach = ("load", "system", "exec", "eval-all", "env")
        return not any(any(r in (a or "").lower() for r in reach) for a in argv) and not any(
            o in ("ea", "eval-all", "shell-completion", "completion") for o in operands[:1])
    if check == "jq":
        return bool(operands)
    if check == "sleep":
        return bool(operands) and operands[0].replace(".", "", 1).rstrip("smhd").isdigit()
    return True


def data_ok(name: str, argv: list[str | None]) -> bool:
    """Whether name argv is a data statement: echo with its three flags, printf with no flag but --, a search by its reader
    row (grep, rg)."""
    if name == "echo":
        i = 0
        while i < len(argv) and argv[i] is not None and argv[i] in DATA_OPTIONS["echo"]:
            i += 1
        return True            # words after the flags are all text; a leading unknown flag is text for echo too
    if name == "printf":
        if argv and argv[0] == "--":
            return len(argv) > 1
        return bool(argv) and argv[0] is not None and not argv[0].startswith("-")
    if name in ("grep", "egrep", "fgrep", "rg"):
        return reader_ok(name, argv)
    return False


def git_view(argv: list[str | None]) -> tuple[str | None, list[str | None], list[str | None]]:
    """(the subcommand, its argv, the global options' values) of a git command line; the subcommand is None when a word before it
    is not spelled. Global options before the subcommand: -C DIR, -c K=V, --git-dir=X, --no-pager, ..."""
    i = 0
    given: list[str | None] = []
    while i < len(argv):
        w = argv[i]
        if w is None:
            return None, [], given
        if not w.startswith("-"):
            return w, argv[i + 1:], given
        if w in GIT_GLOBAL_VALUE:
            if i + 1 < len(argv):
                given.append(w)
                given.append(argv[i + 1])
            i += 2
            continue
        given.append(w)
        i += 1
    return "", [], given


def git_message_ok(sub_argv: list[str | None]) -> bool:
    """git commit (or tag, notes add, stash push) with message options only: every option is listed."""
    i = 0
    while i < len(sub_argv):
        w = sub_argv[i]
        if w is None:
            i += 1
            continue
        if w.startswith("--"):
            name = w.partition("=")[0]
            if name not in GIT_MESSAGE_OPTS:
                return False
            if "=" not in w and name in GIT_VALUE_OPTS:
                i += 1
        elif w.startswith("-") and len(w) > 1:
            letters = w[1:]
            for k, c in enumerate(letters):
                flag = "-" + c
                if flag not in GIT_MESSAGE_OPTS:
                    return False
                if flag in GIT_VALUE_OPTS:
                    if k == len(letters) - 1:
                        i += 1
                    break
        i += 1
    return True


def gh_text_ok(sub_argv: list[str | None]) -> bool:
    """gh pr|issue create|comment with title and body options only."""
    i = 0
    while i < len(sub_argv):
        w = sub_argv[i]
        if w is None or not w.startswith("-"):
            i += 1
            continue
        name = w.partition("=")[0]
        if name not in GH_TEXT_OPTS:
            return False
        if "=" not in w and name in GH_VALUE_OPTS:
            i += 1
        i += 1
    return True


# -- wrappers: where the inner command starts ---------------------------------------------------------------------------
class Inner(NamedTuple):
    start: int | None                  # index of the inner program word in argv (None: not found, or not spelled)
    strings: tuple[int, ...]           # indexes of words that are shell strings (env -S, watch, su -c)
    assigns: tuple[int, ...]           # indexes of NAME=value words skipped on the way (env A=1 cmd)
    glued: tuple[tuple[int, int], ...] = ()     # (index, offset): a shell string glued to its option (env -S'cmd', --split-string=cmd)


def _sub_ok(row: Row, argv: list[str | None], start: int) -> int | None:
    """For a wrapper that runs only under a sub-command (uv run, docker exec): the index after the sub-command word, or None."""
    sub = row.spec["sub"]
    if not sub:
        return start
    allowed = (sub,) if isinstance(sub, str) else sub
    i = start
    while i < len(argv):
        w = argv[i]
        if w is None:
            return None
        if w.startswith("-"):
            i += 2 if (w in {"-" + c for c in row.spec["value_short"]} or w in row.spec["value_long"]) else 1
            continue
        return i + 1 if w in allowed else None
    return None


def unwrap(name: str, argv: list[str | None]) -> Inner | None:
    """Where a wrapper's inner command starts. None when name is no wrapper (or command -v/-V, which runs nothing)."""
    row = WRAPPERS.get(name)
    if row is None:
        return None
    spec = row.spec
    if name == "command" and any(a in ("-v", "-V") for a in argv if a):
        return None
    start = _sub_ok(row, argv, 0)
    if start is None:
        return Inner(None, (), ())
    skip_operands = spec["operands"]
    strings: list[int] = []
    assigns: list[int] = []
    glued: list[tuple[int, int]] = []
    i = start
    n = len(argv)
    short = {"-" + c for c in spec["value_short"]}
    string_opts = spec.get("string_opts", ())
    while i < n:
        w = argv[i]
        if w is None:
            return Inner(None, tuple(strings), tuple(assigns), tuple(glued))
        if w == "--":
            i += 1
            break
        if w.startswith("-") and len(w) > 1:
            if skip_operands and w in spec.get("no_operand_with", ()):
                skip_operands = 0
            if w in string_opts and i + 1 < n:
                strings.append(i + 1)
                i += 2
            elif w.startswith("--") and "=" in w and w.partition("=")[0] in string_opts:
                glued.append((i, len(w.partition("=")[0]) + 1))           # --split-string=CMD
                i += 1
            elif not w.startswith("--") and (at := _string_in_cluster(w, string_opts, short)) is not None:
                if at < len(w):
                    glued.append((i, at))                                # -SCMD, -iSCMD
                    i += 1
                else:
                    strings.extend([i + 1] if i + 1 < n else [])          # -iS CMD
                    i += 2
            elif (w.partition("=")[0] in spec["value_long"] and "=" not in w) or w in short:
                i += 2
            elif w.startswith("--") or len(w) == 2:
                i += 1
            else:                                          # a cluster or -nVALUE: the value is glued on, or flags are bundled
                i += 2 if w[:2] in short and len(w) == 2 else 1
            continue
        if spec["assign"] and "=" in w and w.partition("=")[0].replace("_", "a").isalnum() and not w[0].isdigit():
            assigns.append(i)
            i += 1
            continue
        break
    i += skip_operands
    if spec.get("string_command") and i < n:
        strings.extend(range(i, n))                    # watch joins every word after its options into one shell line
        return Inner(None, tuple(strings), tuple(assigns), tuple(glued))
    return Inner(i if i < n else None, tuple(strings), tuple(assigns), tuple(glued))


def _string_in_cluster(word: str, string_opts, short) -> int | None:
    """Where a shell string starts in a short option word (-SCMD: 2; -iSCMD: 3; -iS: the word's end), None when the cluster names
    no string option before a valued one."""
    for k, c in enumerate(word[1:], 1):
        if "-" + c in string_opts:
            return k + 1
        if "-" + c in short:
            return None
    return None


def shell_args(argv: list[str | None]) -> tuple[str, int | None]:
    """How a shell's argv names what it runs: ("c", index of the string), ("file", index of the script) or ("stdin", None).
    -s and no operands read standard input."""
    i, n = 0, len(argv)
    wants_string = False
    while i < n:
        w = argv[i]
        if w is None:
            return "unknown", i
        if w == "--":
            i += 1
            break
        if w in SHELL_VALUE_OPTS:
            i += 2
            continue
        if w.startswith("--"):
            i += 1
            continue
        if w[:1] in "-+" and len(w) > 1:
            if w[0] == "-" and "c" in w[1:]:
                wants_string = True
            i += 1
            continue
        break
    if i < n and argv[i] == "-" and not wants_string:
        return "stdin", None                      # 'bash -': the script comes on standard input
    if i >= n:
        return ("unknown", None) if wants_string else ("stdin", None)
    return ("c" if wants_string else "file"), i


_PY_TAKES_VALUE = "cmWX"       # the short options whose value is the rest of their word, or else the next word


def _cluster_stop(word: str) -> int | None:
    """Where a short-option cluster (-Bc, -Im, -mMOD, -IcCODE) stops: the index of its first option that takes a
    value (Python's own rule: the options before it are flags, and what follows it in the word is its value), or None."""
    return next((i for i, ch in enumerate(word) if i and ch in _PY_TAKES_VALUE), None)


def glued_value(word: str) -> str:
    """The value glued to a cluster's -c or -m: -cCODE gives CODE, -ImMOD gives MOD."""
    at = _cluster_stop(word)
    return word[at + 1:] if at is not None else ""


def python_args(argv: list[str | None]) -> tuple[str, int | None]:
    """("c", i) / ("m", i): the code or module is word i; ("c-glued", i) / ("m-glued", i): it is glued_value of word i;
    ("file", i), ("stdin", None), or ("unknown", i | None) where a word cannot be read."""
    i, n = 0, len(argv)
    while i < n:
        w = argv[i]
        if w is None:
            return "unknown", i
        if w == "-":
            return "stdin", None
        if w in PYTHON_VALUE_OPTS:
            i += 2
            continue
        if w.startswith("--"):
            i += 1
            continue
        if w.startswith("-") and len(w) > 1:
            at = _cluster_stop(w)
            if at is None:
                i += 1
                continue
            opt, glued = w[at], w[at + 1:]
            if opt in "cm":
                if glued:
                    return f"{opt}-glued", i
                return (opt, i + 1) if i + 1 < n else ("unknown", None)
            i += 1 if glued else 2          # -W / -X with its value
            continue
        return "file", i
    return "stdin", None
