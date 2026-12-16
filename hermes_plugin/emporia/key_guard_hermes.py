"""The key guard's rules about Hermes itself: a child Hermes, Hermes's secret files, and the plugin's own files.

* A command that starts another Hermes agent turn (`hermes -z`, `hermes chat`, `hermes -q`, bare `hermes`, with or
  without `-p NAME`) runs outside this turn's guards, and with `-z` it approves its own actions: the person is asked.
  `--yolo` on a hermes command line, `/yolo` typed into a process, and a `HERMES_YOLO*` or `approvals.mode` override
  there are refused (they turn every later ask into a yes).
* A Hermes home's `.env` and `auth.json` (this profile's, any other profile's, the root profile's, `~/.hermes`) are
  not read or named by an agent's own tools. A project's own `.env` elsewhere is not touched by this.
* The plugin's own files (the folder this guard runs from, and `<home>/plugins/emporia/`) are not written, moved,
  edited in place, chmod-ed, truncated or redirected onto by an agent's tools; reading them is fine.
* Hermes's `manage_connections` tool (1.0.3: it installs, replaces, turns off and removes plain MCP servers) leaves
  Emporia's own server (`mcp_servers.emporia`, written by `hermes emporia setup`) to the person, and what any server it
  installs would run (command, args, cwd, env names and values, headers, url) is judged as a command would be. A
  server under another name that runs Emporia's runtime or names an `EMPORIA_*` setting is the person's as well. The
  arguments are read as Hermes reads them after its coercion (JSON written as a string is decoded). The same changes by
  the terminal (`hermes mcp remove|disable|add|... emporia`, `hermes config set mcp_servers.emporia...`) are refused.

Imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import fnmatch
import itertools
import json
import os
import re
from pathlib import Path

try:
    from . import _shell as _sh
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _shilu
    from pathlib import Path as _SHPath
    _shspec = _shilu.spec_from_file_location("emporia_shell_loader", _SHPath(__file__).with_name("_shell.py"))
    _sh = _shilu.module_from_spec(_shspec)
    _shspec.loader.exec_module(_sh)

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _verdict = _sh.sibling(__file__, "verdict")

SECRETS = (_verdict.text("secrets.read"))
PLUGIN_FILES = (_verdict.text("plugin.files"))
EMPORIA_SERVER = (_verdict.text("hermes.own_server"))
YOLO = (_verdict.text("hermes.yolo"))
APPROVE_CHILD = (_verdict.text("hermes.child_turn"))

try:
    from . import _common
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _common = _sh.sibling(__file__, "_common")

try:
    from . import shell_read as _sr
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _sr = _sh.sibling(__file__, "shell_read")
try:
    from . import hermes_policy as _policy, hermes_tree as _tree
except ImportError:                                  # loaded as a bare file (tests, tools): the neighbors, by path
    import importlib.util as _hilu
    import sys as _hsys
    for _hname in ("hermes_tree", "hermes_policy"):
        _hspec = _hilu.spec_from_file_location(f"emporia_{_hname}", Path(__file__).with_name(f"{_hname}.py"))
        _hmod = _hsys.modules.get(f"emporia_{_hname}") or _hilu.module_from_spec(_hspec)
        if f"emporia_{_hname}" not in _hsys.modules:
            _hsys.modules[f"emporia_{_hname}"] = _hmod
            _hspec.loader.exec_module(_hmod)
    _tree, _policy = _hsys.modules["emporia_hermes_tree"], _hsys.modules["emporia_hermes_policy"]
#: A statement's words, and a text with its quotes undone: the one reader's (`shell_read`).
_tokens, _split_words, unquoted = _sr.words, _sr.split_words, _sr.unquoted

APPROVE_UNKNOWN = (_verdict.text("hermes.unknown_call"))
PERSON_COMMAND = (_verdict.text("hermes.person_command"))
ASK_COMMAND = (_verdict.text("hermes.ask_command"))
ASK_UNCLASSIFIED = (_verdict.text("hermes.unclassified_command"))

_READ_ARGS = ("command", "cmd", "path", "file_path", "paths", "code", "script", "pattern", "glob", "directory", "dir",
              "target", "query")
_CODE_ARGS = ("command", "cmd", "code", "script")
_WRAPPERS = frozenset({"env", "nohup", "timeout", "sudo", "exec", "command", "time", "nice", "setsid", "stdbuf", "doas",
                       "ionice", "xargs", "builtin", "watch", "uv", "uvx", "poetry", "pipx", "pdm", "rye", "run", "npx"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: Hermes's top-level flags that take a value (hermes_cli/_parser.py): what follows one is not the subcommand.
_VALUED = frozenset({"-p", "--profile", "-m", "--model", "--provider", "--reasoning", "-t", "--toolsets", "-r",
                     "--resume", "--in", "-s", "--skills", "--usage-file", "--cpu-profile"})
_TURN_FLAGS = ("-z", "--oneshot", "-q", "--query", "--query-file")
_YOLO_ENV = re.compile(r"\bHERMES_YOLO\w*|\bapprovals?[.:]\s*(?:mode|cron_mode)\b|\bapprovals\s*\.\s*\w+\s*=", re.I)
_TYPED_YOLO = re.compile(r"(?m)^[^\S\n]*/yolo\b")          # the spaces before it on its own line: blank lines above are other lines




class _Unknown(list):
    """The words after `hermes` of a call that Emporia cannot read (a word the shell builds): always empty, and a type of its own, so the ask
    can say what it is."""






#: The commands of a shell text (`shell_read.command_statements`)
#: wherever the shell starts one (inside parentheses, braces, `if`, loops, `case`, a command substitution, after `!`). The one reader of
#: the compound structure, so every Hermes rule below sees a command in any of those places as the plain command.
compound = _sr.command_statements
#: A word `hermes` anywhere in a text (not a part of a longer name, a path's folder or an option).
_HERMES_WORD = re.compile(r"(?<![\w./-])hermes(?![\w-])", re.I)
_WRAPPER_VALUED = {"xargs": frozenset(("-I", "-n", "-L", "-P", "-s", "-d", "-E", "-a", "-J")),
                   "timeout": frozenset(("-s", "-k", "--signal", "--kill-after")), "nice": frozenset(("-n",)),
                   "env": frozenset(("-u", "-C", "-S", "--unset", "--chdir")), "su" "do": frozenset(("-u", "-g", "-C", "-h", "-p", "-D", "-r", "-t", "-U", "-T", "-R", "--user", "--group", "--role", "--type",
                                                                                  "--other-user", "--host", "--prompt", "--chdir", "--chroot", "--close-from")),
                   "doas": frozenset(("-u", "-C")), "ionice": frozenset(("-c", "-n", "-p")), "stdbuf": frozenset(("-i", "-o", "-e"))}
_FIND_EXEC = frozenset(("-exec", "-execdir", "-ok", "-okdir"))


def _statements(text: str, split, shell: bool = True) -> list[str]:
    """The statements of a shell text: the splitter's, and every command of its compound structure (`compound`)."""
    out = list(split(text))
    if shell and compound is not None:
        try:
            seen = set(out)
            out += [c for c in compound(text) if c not in seen]
        except Exception:  # noqa: BLE001 — the splitter's statements stand
            pass
    return out


def _past_wrappers(words: list[str]) -> int:
    """The index of the first word that is no wrapper (env assignment, `nohup`, `exec`, `command`, `time`, `xargs` and
    its options, a duration) and no option of one."""
    i, wrapper = 0, ""
    while i < len(words):
        w, base = words[i], words[i].rsplit("/", 1)[-1]
        if re.match(r"\w+=", w) or re.fullmatch(r"\d+[smhd]?", w) or w == "!":
            i += 1
        elif base in _WRAPPERS:
            wrapper = base
            i += 1
        elif w.startswith("-") and wrapper:
            i += 2 if w in _WRAPPER_VALUED.get(wrapper, ()) else 1
        else:
            break
    return i


#: Subcommands with a door among their own options or sub-words (`config set KEY`, `profile delete`, `cron create`, ...): a word after one
#: that the shell builds may be the door, so the call is read as unknown. After any other subcommand (`send`, `skills`, `status`) a word
#: the shell builds is a value, never a door.
_DOOR_SUBS = frozenset({"config", "profile", "pairing", "dump", "approvals", "backup", "cron", "plugins", "plugin", "tools", "mcp", "hooks",
                        "webhook", "import", "setup", "uninstall"})


def _sub_place(rest: list[str]) -> int | None:
    """The index in `rest` of the subcommand's place (the first word that is no option and no option's value), or None."""
    i = 0
    while i < len(rest):
        w = rest[i]
        flag = w.split("=", 1)[0]
        if flag in ("--version", "-V", "--help", "-h") or not w.startswith("-"):
            return i
        i += 2 if (flag in _VALUED or is_long(flag, _VALUED)) and "=" not in w else 1
    return None


_COARSE_OPAQUE = re.compile(r"[$*?\[" + chr(96) + r"]|\{\S*?(?:,|\.\.)")


def _coarse_opaque(stmt: str) -> bool:
    """Whether a statement the lexer and the word splitter cut differently (a quote left open, a parenthesis glued to a word) holds a
    sign of a word the shell builds anywhere, quoted or not: the two cuts cannot be lined up, so no word is trusted to be plain."""
    return _COARSE_OPAQUE.search(stmt) is not None


def _unreadable(stmt: str, rest: list[str]) -> bool:
    """Whether a Hermes call's words after `hermes` hold one that is no plain literal (`shell_read.opaque_words`) where it can change what runs: at
    or before the subcommand's place (unless it is wholly inside double quotes, one word, the value of an option such as `-p`), or after a
    subcommand with a door among its words (`_DOOR_SUBS`), or with no subcommand at all; or a tilde in the subcommand's place. The
    call is then read as one of an unknown subcommand (`hermes {backup,}`, `hermes ba*`, a hermes call with a substitution all come out as `hermes`
    and a word nobody can read; the guards ask in the person's turn, block elsewhere). A value after a plain subcommand (`hermes send
    "$MSG"`, `hermes skills show wudaosports-*`, `hermes send [ok]`) is no door: only an unquoted variable or substitution there (it may
    split into options, `--yolo`) still makes the call unknown."""
    if not rest:
        return False
    spans: list = []
    flags = _sr.opaque_words(stmt, spans)
    if len(flags) != len(_tokens(stmt)):
        return any(flags) or _coarse_opaque(stmt)
    tail = flags[len(flags) - len(rest):]
    where = spans[len(flags) - len(rest):]
    place = _sub_place(rest)
    plain = [w for w in rest if not w.startswith("-")]
    if bool(plain) and plain[0].startswith("~"):
        return True
    if place is None or (rest[place].lower() in _DOOR_SUBS and place < len(rest) - 1 and any(tail[place + 1:])):
        return any(tail)
    for k, opaque in enumerate(tail):
        if opaque:
            raw = stmt[where[k][0]:where[k][1]]
            if k <= place or "$" in raw or _TICK in raw:
                if k == place or not _whole_double_quoted(raw):
                    return True
    return False


def _whole_double_quoted(raw: str) -> bool:
    """Whether a word as written is one double-quoted piece (a quoted variable, a quoted substitution with blanks in it): one word whatever it holds, never two."""
    return len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"' and '"' not in raw[1:-1]


_PLACEHOLDER = re.compile(r"\$\{[^}]*\}?|\$\(\)|\$\w+|\$[@*#?$!-]|[\x60$]")
_BRACE_GROUP = re.compile(r"\{[^{}]*\}")


def _may_spell_hermes(word: str) -> bool:
    """Whether a command word that is no plain literal can be `hermes` once the shell has built it: its name, with each variable,
    substitution and brace group as any text, matches `hermes` (`her$x`, `herm?s`, `*mes`), and holds at least one letter of its own
    (`$EDITOR` alone says nothing)."""
    base = word.rsplit("/", 1)[-1]
    if not any(c in base for c in "$*?[{" + _TICK):
        return False
    pattern = _PLACEHOLDER.sub("*", _BRACE_GROUP.sub("*", base))
    return any(c.isalpha() for c in pattern) and fnmatch.fnmatchcase("hermes", pattern)


_CALL_PAREN = re.compile(r"[\w.\]'\"]\(")                  # a word character, a dot, a closing bracket or quote, then `(`
_EXTGLOB_PAREN = re.compile(r"[@+!*?]\(|\$\(|[<>]\(")      # ... unless the parenthesis opens an extglob group or a substitution


def _unreadable_head(stmt: str, words: list[str], i: int, wide: bool = True) -> bool:
    """Whether the command word `words[i]` is one nobody can read: a variable, a substitution (an odd number of backquotes),
    or any word that is no plain literal (`shell_read.opaque_words`: a brace list, a glob, an extglob group). Asked only in a text that
    holds `hermes` anywhere (as a substring), so it may be the one that runs."""
    head = words[i]
    if "$" in head or head.count(_TICK) % 2:
        return True
    if not wide:
        return False
    if _CALL_PAREN.search(head) and not _EXTGLOB_PAREN.search(head):
        return False                    # `print('hermes')`, `f()`: a call's parenthesis glued to a word, no command word (second look P-1)
    flags = _sr.opaque_words(stmt)
    return flags[i] if len(flags) == len(words) and i < len(flags) else any(flags) or _coarse_opaque(stmt)


def _with_unknown(stmt: str, rest: list[str], code: bool = False):
    """The call as read, and first, when it holds a word nobody can read, as a call of an unknown subcommand (not in Python code: a
    dollar sign there is no shell word)."""
    unknown = not code and _unreadable(stmt, rest)
    if unknown:
        yield stmt, _Unknown()
    yield stmt, rest


#: The names the shell's own input has as a file (built from parts: a literal path of the process table trips Hermes's install scan).
_STDIN_FILES = ("/dev/stdin", "/dev/fd/0", "/pro" + "c/self/fd/0")


def _reads_stdin(words: list[str], i: int) -> bool:
    """Whether the command at `words[i]` is a shell (or `source`/`.` of `/dev/stdin`) that runs the text it is given: a shell
    with no `-c` and no script file (`sh`, `bash -s`, `bash -`), `source /dev/stdin`, `bash /dev/stdin`, or one that runs a process
    substitution's output as a file."""
    head = words[i].rsplit("/", 1)[-1]
    rest = words[i + 1:]
    if (head in _SHELLS or head in ("source", ".")) and any(w.startswith("<(") or "=<(" in w for w in words):
        return True                                  # `bash <(echo ...)`, `source <(...)`, `BASH_ENV=<(...) bash -c :`: a file the shell runs
    if head in ("source", "."):
        return any(w in _STDIN_FILES + ("-",) for w in rest)
    if head not in _SHELLS:
        return False
    if any(w.startswith("-") and not w.startswith("--") and "c" in w[1:] for w in rest):
        return False
    return all(w.startswith("-") or w in _STDIN_FILES or w.startswith("<") for w in rest)


def _text_words(word: str) -> str:
    """The text a word hands a shell when it is echoed or printed: `\\n` read as a line end, as `printf` and `echo -e` do."""
    return word.replace("\\n", "\n") if "\\n" in word else word


def _piped_text(statements, split, depth: int, aliases, dynamic: bool):
    """The calls in text that is piped to a shell (an echo or printf of a Hermes command, then a pipe into sh or bash -s): when one
    statement of the text is a shell that reads its input, the words of each of the others, when they hold `hermes`, are shell text."""
    parsed = [_tokens(stmt) for stmt in statements]
    feeds = any(any("<(" in w for w in words) and any(w.rsplit("/", 1)[-1] in _SHELLS or w in ("source", ".") for w in words)
                for words in parsed)
    if not feeds and not any(_past_wrappers(w) < len(w) and _reads_stdin(w, _past_wrappers(w)) for w in parsed):
        return                                       # (`feeds`: `timeout 5 bash <(echo ...)`, `BASH_ENV=<(echo ...) bash -c :`: a file a shell runs)
    for words in parsed:
        i = _past_wrappers(words)
        if i < len(words) and _reads_stdin(words, i):
            continue
        text = " ".join(_text_words(w) for w in words[i + 1:] if not w.startswith("-"))
        if "hermes" in text.lower():
            yield from _hermes_calls(_statements(text, split), split, depth + 1, aliases, dynamic)


#: Programs that never run their arguments: a statement that starts with one of them is no launcher, so a word `hermes` after it
#: is an argument (`echo hermes`, `grep hermes log`, `which hermes`). A statement that starts with any other program and holds the
#: word `hermes` (or a path ending in it) later may be that program running it (`strace -f hermes backup`, `flock l hermes ...`,
#: `su -c 'hermes ...'`), so it is read from that word as a Hermes call: one rule for every launcher, none of them listed.
_NEVER_RUNS = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg", "cat", "ls", "which", "type", "man", "head", "tail",
                         "wc", "file", "stat", "test", "[", "cd", "pwd", "true", "false", "pgrep", "pkill", "killall", "whereis", "gh"})
_GIT_READS = frozenset({"log", "show", "diff", "grep", "commit", "tag", "notes", "blame", "status"})
#: Programs that take a command string as one word and run it: a quoted word with blanks in it is shell text only after one of these (or
#: after a wrapper, `watch 'hermes status'`). Anywhere else (a commit message, a search pattern) it is a sentence.
_TAKES_COMMAND = frozenset({"su", "script", "ssh", "sed", "vim", "vi", "nvim", "gdb", "parallel", "tmux", "screen", "at", "xargs",
                            "watch", "runuser", "doas", "busybox", "flock", "env", "timeout", "nohup", "setsid", "unbuffer", "git"})
#: The value of these options is a user or group name (`journalctl -u hermes`, `runuser -u hermes -- ...`), not a command. A `hermes` with
#: nothing after it is a name too (`systemctl restart hermes`, `docker compose up hermes`): a program that had a tty could start a chat
#: with it, and a tool call has none.
_NAME_FLAGS = frozenset({"-u", "-g", "-U", "-G"})
_LAUNCH_BUDGET = 40000                      # words read over all the places `hermes` stands in one statement
_WORDS_IN_WORD = 8                          # places of `hermes` read in one word that holds a command line


def _never_runs(words: list[str], i: int) -> bool:
    """Whether the command word at `words[i]` is a program that does not run its arguments (`_NEVER_RUNS`, `git log|show|diff|grep`)."""
    head = words[i].rsplit("/", 1)[-1]
    if head == "git":
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            j += 2 if words[j] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        return j < len(words) and words[j] in _GIT_READS
    return head in _NEVER_RUNS


def _launched(stmt: str, words: list[str], i: int, split, depth: int, aliases, dynamic: bool):
    """The calls in a statement whose first word is some program (`i`: its index; past the words when only wrappers stand there): from
    each later word that is `hermes` (or a path ending in it) on, as a Hermes call, since the program may run it; and, in each word
    that holds a command line (`su -c 'hermes ...'`, `watch 'hermes status'`, `sed -n '1e hermes ...'`), from each word `hermes`
    that has words after it, as shell text. A `hermes` last in the statement, or after `-u`, is a name. Past `_LAUNCH_BUDGET` words, a call of an unknown subcommand."""
    if depth >= 3 or (i < len(words) and _never_runs(words, i)):
        return
    places = [k for k in range(i + 1, len(words) - 1) if words[k].rsplit("/", 1)[-1] == "hermes" and words[k - 1] not in _NAME_FLAGS]
    if len(places) * len(words) > _LAUNCH_BUDGET:
        yield stmt, _Unknown()
        return
    for k in places:
        yield from _with_unknown(stmt, words[k + 1:])
    head = words[i].rsplit("/", 1)[-1] if i < len(words) else ""
    if i < len(words) and head not in _TAKES_COMMAND and " " not in words[i]:
        return                                   # a sentence after an ordinary program (a commit message, a pattern) is no command
    for w in words[0 if i >= len(words) else i:][:64]:
        if " " in w and "hermes" in w and len(w) <= 20000 and not (head == "git" and "!" not in w):
            for m in itertools.islice(_HERMES_WORD.finditer(w), _WORDS_IN_WORD):
                if w[m.end():].strip():
                    yield from _hermes_calls(_statements(w[m.start():], split), split, depth + 1, aliases, dynamic, False)


def _hermes_calls(statements, split, depth: int = 0, aliases=frozenset(), dynamic: bool | str = False,
                  launched: bool = True, code: bool = False):
    """The words after `hermes` of each statement that runs it (behind env vars and wrappers; inside `sh -c "..."`, `eval`,
    `find -exec`; as `python -m hermes_cli.main`, as a command substitution that finds it, and by an alias set in the same
    text). `dynamic`: the text holds a word `hermes`, so a command word that is a variable or a substitution may be it
    (read as a call of an unknown subcommand: the guards then ask or block). `code`: the text is Python, not a shell's: no word of it is
    read as one the shell builds (its calls are the code reader's, `_code_calls`)."""
    if depth < 3:
        yield from _piped_text(statements, split, depth, aliases, dynamic)
    for stmt in statements:
        words = _tokens(stmt)
        i = _past_wrappers(words)
        if i >= len(words):
            if launched:
                yield from _launched(stmt, words, i, split, depth, aliases, dynamic)      # `env -S 'hermes ...'`, `watch 'hermes ...'`
            continue
        if words[i][:2] == _OPENS_SUBST or words[i][:1] == _TICK:      # the command is built by a substitution
            j = next((k for k in range(i, len(words)) if words[k][-1:] in (")", _TICK)), None)
            if j is not None and words[j].rstrip(")" + _TICK).rsplit("/", 1)[-1].lower() == "hermes":
                yield from _with_unknown(stmt, words[j + 1:], code)
            elif dynamic and not code and words[i].lstrip(_OPENS_SUBST + _TICK).rsplit("/", 1)[-1].lower() != "hermes":
                yield stmt, _Unknown()                      # (a substitution that runs hermes itself is read as its own command)
            continue
        head = words[i].rsplit("/", 1)[-1]
        if head == "hermes" or head in aliases:
            yield from _with_unknown(stmt, words[i + 1:], code)
        elif head in _SHELLS and depth < 3:
            for j, w in enumerate(words[i + 1:-1], i + 1):
                if w.startswith("-") and "c" in w[1:] and not w.startswith("--"):
                    yield from _hermes_calls(_statements(words[j + 1], split), split, depth + 1, aliases, dynamic)
            yield from _here_string(words, i, split, depth, aliases, dynamic)
        elif head in ("source", ".") and depth < 3:
            yield from _here_string(words, i, split, depth, aliases, dynamic)
        elif head == "trap" and depth < 3:
            body = next((w for w in words[i + 1:] if not w.startswith("-") or w == "-"), "")      # `trap [--] 'TEXT' SIGNAL`
            if body not in ("", "-"):
                yield from _hermes_calls(_statements(body, split), split, depth + 1, aliases, dynamic)
        elif head == "eval" and depth < 3:
            yield from _hermes_calls(_statements(" ".join(words[i + 1:]), split), split, depth + 1, aliases, dynamic)
        elif head == "find" and depth < 3:
            for j, w in enumerate(words[i + 1:], i + 1):
                if w in _FIND_EXEC:
                    run = []
                    for each in words[j + 1:]:
                        if each in (";", "+"):
                            break
                        run.append(each)
                    yield from _hermes_calls([" ".join(_sr.quote(r) for r in run)], split, depth + 1, aliases, dynamic)
        elif re.fullmatch(r"(?:python|pypy)[\d.]*|py", head):
            yield from _python_hermes(stmt, words[i + 1:], split, depth, aliases)
        elif not code and ((dynamic and _unreadable_head(stmt, words, i, dynamic is True)) or _may_spell_hermes(words[i])):
            yield stmt, _Unknown()                          # a command word nobody can read, and `hermes` is in the text
        if launched and head != "hermes" and head not in aliases:
            yield from _launched(stmt, words, i, split, depth, aliases, dynamic)


def _here_string(words: list[str], i: int, split, depth: int, aliases, dynamic: bool):
    """The calls in a here-string handed to a shell or `source` (`bash <<< 'hermes backup'`): its text is run as the shell's input."""
    for j, w in enumerate(words[i + 1:], i + 1):
        if w.startswith("<<<"):
            text = w[3:] or (words[j + 1] if j + 1 < len(words) else "")
            yield from _hermes_calls(_statements(text, split), split, depth + 1, aliases, dynamic)


#: A call that starts a program from code: `subprocess.run|Popen|call|check_output|check_call`, `os.system|popen|exec*|spawn*`,
#: `asyncio.create_subprocess_*` (also imported by name: `from subprocess import run`).
_CODE_CALL = re.compile(r"\b(?:run|Popen|call|check_output|check_call|getoutput|getstatusoutput|system|popen|exec\w*|spawn\w*|"
                        r"posix_spawnp?|create_subprocess_exec|create_subprocess_shell)\s*\(")
_QUOTED_START = re.compile(r"[rbfuRBFU]{0,2}['\"]")
_CODE_SCAN = 2048                                   # characters of one call's arguments that are read
_CODE_CALLS = 16                                    # calls of one text that are read


def _call_literals(text: str, at: int):
    """(the string literals of one call's arguments, as (text, nesting) pairs; the nesting is 0 for a direct argument and 1
    inside a list or tuple, whether the argument list starts with a literal or a list that starts with one). Read from
    just after the call's `(` to its closing parenthesis, or `_CODE_SCAN` characters."""
    lits, depth, j, n = [], 0, at, min(len(text), at + _CODE_SCAN)
    first = None
    while j < n:
        c = text[j]
        if c in "'\"":
            k = j + 1
            while k < n and text[k] != c:
                k += 2 if text[k] == "\\" else 1
            lits.append((text[j + 1:k], depth))
            j = k + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        j += 1
    rest = text[at:n].lstrip()
    if rest[:1] in "[(":
        rest = rest[1:].lstrip()
    first = bool(_QUOTED_START.match(rest))
    return lits, first


def _code_calls(text: str, split, depth: int):
    """Hermes started from code: the subprocess module's run, Popen, call and check_output with an argument list or a shell string, the os
    module's system, popen, exec and spawn functions, with literals for the words. The program and its words are read from the call's string literals and run as the
    shell text they are (so `['sh', '-c', 'hermes setup']` and the compound forms are read too). A call whose first word
    is no literal, in a text that holds a word `hermes`, comes out as a call of an unknown subcommand (never as none)."""
    if depth >= 3 or "hermes" not in text.lower():
        return
    mentions = bool(_HERMES_WORD.search(text))
    for count, m in enumerate(_CODE_CALL.finditer(text)):
        if count >= _CODE_CALLS:
            if mentions:
                yield text[m.start():m.start() + 200], []
            return
        lits, literal = _call_literals(text, m.end())
        stub = text[m.start():m.start() + 200]
        if not lits:
            if mentions and not literal:
                yield stub, []
            continue
        starts = m.group().startswith(("exec", "spawn", "posix_spawn"))
        if starts:
            listed = [t for t, d in lits if d >= 1]
            args = listed[1:] if listed else [t for t, _d in lits][2:]
            words = [lits[0][0]] + args
        else:
            words = [] if lits[0][1] == 0 else [t for t, d in lits if d >= 1]
        found = False
        if words and (words[0].rsplit("/", 1)[-1] in ("hermes", "sh", "bash", "zsh", "dash", "ksh", "python", "python3", "env")
                      or any(_HERMES_WORD.search(w) for w in words)):
            statement = " ".join(_sr.quote(w) for w in words)
            for call in _hermes_calls(_statements(statement, split), split, depth + 1, frozenset(), mentions):
                found = True
                yield call
        for k, (lit, d) in enumerate(lits):
            if "hermes" in lit.lower() and (" " in lit.strip() or (k == 0 and d == 0 and not starts)):
                # a shell string (`shell=True`, `os.system`, `shlex.split`)
                for call in _hermes_calls(_statements(lit, split), split, depth + 1, frozenset(), mentions):
                    found = True
                    yield call
        if not found and mentions and not literal:
            yield stub, []


_PY_VALUED = frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"})


def _python_hermes(stmt: str, args: list[str], split, depth: int, aliases):
    """Hermes called through python: `-m hermes_cli.main` (also glued, `-mhermes_cli`), `hermes_cli/main.py` by path,
    `-c` code (shell text, or `runpy` of hermes_cli). A python call whose words mention `hermes_cli` and that cannot be
    read comes out as a call of an unknown subcommand (the guards then ask or block), never as no call."""
    i = 0
    while i < len(args):
        w = args[i]
        if w == "-m" or (w.startswith("-m") and not w.startswith("--")):
            mod = args[i + 1] if w == "-m" and i + 1 < len(args) else w[2:]
            if "hermes_cli" in mod:
                yield stmt, args[i + 2 if w == "-m" else i + 1:]
                return
            break
        if w == "-c" or (w.startswith("-c") and len(w) > 2 and not w.startswith("--")):
            code = args[i + 1] if w == "-c" and i + 1 < len(args) else w[2:]
            if depth < 3:
                yield from _hermes_calls(_statements(code, split, False), split, depth + 1, aliases, bool(_HERMES_WORD.search(code)))
                yield from _code_calls(code, split, depth + 1)
            if "hermes_cli" in code:
                yield stmt, []                      # runpy / import of hermes_cli: unknown subcommand
            return
        if not w.startswith("-"):
            if "hermes_cli" in w:
                yield stmt, args[i + 1:]
                return
            break
        i += 2 if w in _PY_VALUED else 1
    if any("hermes_cli" in w for w in args):       # fail closed: mentioned, not parsed
        yield stmt, []


def is_long(flag: str, names) -> bool:
    """Whether `flag` (a word's part before any `=`) spells one of the long options `names`: argparse takes any prefix of a
    long option (`--show-k`), and `--opt=value`. Hermes sets no `allow_abbrev=False` (hermes_cli/subcommands/*.py)."""
    return len(flag) > 2 and flag.startswith("--") and any(n.startswith(flag) for n in names)


def has_long(words, name: str) -> bool:
    """Whether a long option, in any spelling argparse reads as it (a prefix of it, with or without `=value`), is among `words`."""
    return any(is_long(w.split("=", 1)[0], (name,)) for w in words)


def _subcommand(rest: list[str]):
    """(subcommand or None, whether a flag starts a turn by itself) of the words after `hermes`."""
    turn, i = False, 0
    while i < len(rest):
        w = rest[i]
        flag = w.split("=", 1)[0]
        if flag in _TURN_FLAGS or is_long(flag, _TURN_FLAGS) or (w.startswith("-z") and not w.startswith("--")):
            turn = True
        if flag in ("--version", "-V", "--help", "-h"):
            return "info", turn
        if not w.startswith("-"):
            return w, turn
        i += 2 if (flag in _VALUED or is_long(flag, _VALUED)) and "=" not in w else 1
    return None, turn


def _digest(text: str) -> str:
    return _verdict.digest_text(text)


_OPENS_SUBST, _TICK = "$" + "(", chr(96)
_ALIAS = re.compile(r"""\balias\s+(?:--\s+|[\w.-]+=\S*\s+)*(\w+)=['"]?(?:\S*/)?hermes\b""")
_ESCAPE_CODE = re.compile(r"\\x([0-9a-fA-F]{2})|\\([0-7]{3})|\\u([0-9a-fA-F]{4})")
_QUOTE_MARKS = re.compile(r"""[\\'"]""")
#: `hermes` as a folder or a host (`.hermes/`, `/opt/hermes`, `hermes-agent`, `hermes.example`) is no command.
_HERMES_FOLDER = re.compile(r"(?<=[./])hermes|hermes(?=[/.-])")


def _despelled(text: str) -> str:
    """`text` with the quotes and backslashes of a word taken out and `\\x68`-style escapes decoded: the letters the shell puts
    together (`her''mes`, `her\\mes`, `$'\\x68ermes'`). Only for asking whether a name may be spelled in parts; no statement is cut from it."""
    if not any(c in text for c in "'\"\\"):
        return text
    text = _ESCAPE_CODE.sub(lambda m: chr(int(m.group(1) or m.group(2) or m.group(3), 8 if m.group(2) else 16)), text)
    return _QUOTE_MARKS.sub("", text)


_HER = re.compile(r"(?<![A-Za-z])her(?![A-Za-z])")
_MES = re.compile(r"(?<![A-Za-z])mes(?![A-Za-z])")
_GLOB_SIGN = re.compile(r"[*?\[]")


def _glob_words(plain: str):
    """The blank-separated words that hold a glob sign (cut by `split` first: one pattern with a `\\S*` in front is quadratic on a long word)."""
    return (w for w in plain.split() if _GLOB_SIGN.search(w))


def _names_hermes(plain: str) -> bool:
    """Whether a text, quotes and backslashes taken out (`_despelled`), may spell `hermes` somewhere: the word, or its two halves `her` and
    `mes` as words of their own in either order (`x=mes; her$x`, `c=(her mes)`), or a word with a glob sign that matches it (`herm?s`),
    outside the folder and host forms (`_HERMES_FOLDER`). A command word the shell builds is then a call of an unknown name."""
    plain = _HERMES_FOLDER.sub("", plain)
    return ("hermes" in plain or bool(_HER.search(plain) and _MES.search(plain))
            or any(_may_spell_hermes(w) for w in itertools.islice(_glob_words(plain), 64)))


def _spelled(raw: str) -> list[str]:
    """`raw` and the other ways the shell reads it (quotes undone, ANSI-C quotes decoded): the word `hermes` can be
    spelled `her""mes`, so each reading is looked at."""
    return list(dict.fromkeys([raw, *_sr.spellings([raw])]))


def _calls(args: dict, split):
    for key in _CODE_ARGS:
        for raw in _texts(args.get(key)):
            for lined in _sr.line_readings(raw):
                for text in _spelled(lined):
                    text_is_raw = text == lined
                    code = key == "code"
                    if text_is_raw:
                        plain = _despelled(text)
                        dyn = _names_hermes(plain)
                        reads = "hermes" in plain.lower() or dyn
                    else:
                        dyn = "vars" if _HERMES_WORD.search(text) else False    # (a spelling asks only about a variable or substitution as the command word)
                        reads = "hermes" in text.lower()
                    if not reads:
                        continue
                    for stmt, rest in _hermes_calls(_statements(text, split, not code), split, 0,
                                                    frozenset(_ALIAS.findall(_despelled(text))), dyn and not code, not code, code):
                        if not rest:
                            yield stmt, rest           # the words as written (a `$` word is unknown whatever filling makes of it)
                    for filled in dict.fromkeys((_filled(text, False), _filled(text))):   # `h=hermes; $h config set ...`
                        yield from _hermes_calls(_statements(filled, split, not code), split, 0,
                                                 frozenset(_ALIAS.findall(_despelled(filled))), dyn and not code, not code, code)
                        if text_is_raw:
                            yield from _code_calls(filled, split, 0)      # (code reads its own quotes: a spelling has none left)


def yolo(args: dict, split) -> dict | None:
    """A block for Hermes started with its approvals off, or `/yolo` typed into a process."""
    if any(_TYPED_YOLO.search(t) for key in ("data", "input") for t in _texts(args.get(key))):
        return _verdict.block(YOLO)
    for stmt, rest in _calls(args, split):
        if has_long(rest, "--yolo") or _YOLO_ENV.search(stmt):
            return _verdict.block(YOLO)
    return None


def prints_help(rest) -> bool:
    """Whether the words after `hermes` only print help: a command of the installed tree with `-h` or `--help`, which Hermes's
    parser answers before anything runs (the policy's help row, `hermes_policy.classify`, reads it the same way). A call the
    guard cannot read (a word the shell builds) never is."""
    if isinstance(rest, _Unknown) or not rest:
        return False
    call = _tree.read(list(rest))
    return call.helps and call.known


def child_turn(args: dict, split) -> dict | None:
    """An ask for a command that starts another agent turn (bare `hermes`, `chat`, `-z`, `-q`); else None."""
    for stmt, rest in _calls(args, split):
        if prints_help(rest):
            continue
        sub, turn = _subcommand(rest)
        if sub in (None, "chat") or turn:
            return _verdict.ask(APPROVE_UNKNOWN if isinstance(rest, _Unknown) else APPROVE_CHILD,
                                f"emporia-hermes-{_digest(stmt)}")
    return None


# -- the host's own command line: `claude` -------------------------------------------------------------------------------------------------
HOST_PERSON_COMMAND = (_verdict.text("host.person_command"))
HOST_CHILD_TURN = (_verdict.text("host.child_turn"))
#: `claude` options that start it with other hooks, permissions or servers than the person wired: the person's.
_CLAUDE_OPTIONS = ("--settings", "--setting-sources", "--bare", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                   "--permission-mode", "--mcp-config", "--strict-mcp-config", "--plugin-dir", "--append-system-prompt-file")
#: `claude SUB ACTION` that change what it is set up with (the person's), and the reads that change nothing.
_CLAUDE_WRITES = {"mcp": {"add", "add-json", "add-from-claude-desktop", "remove", "reset-project-choices"}, "config": {"set", "add", "remove"},
                  "plugin": {"install", "uninstall", "enable", "disable", "update", "marketplace"}, "plugins": {"install", "uninstall", "enable",
                                                                                                           "disable", "update", "marketplace"}}
_CLAUDE_READS = frozenset({"doctor", "update", "--version", "-v", "--help", "-h", "help", "mcp", "config", "plugin", "plugins", "migrate-installer",
                           "install", "setup-token", "auth"})


def host_cli(args: dict, split) -> tuple[dict | None, dict | None]:
    """(block, ask) for a `claude` command (the host's own launcher), read as `hermes chat` is: what rewrites its settings or starts it
    with hooks or permissions of its own is a block, anything else that starts another agent turn (`claude -p ...`, bare `claude`) is an ask,
    and its reads (`claude mcp list`, `--version`, `doctor`) pass."""
    ask = None
    for key in _CODE_ARGS:
        for text in _texts(args.get(key)):
            for stmt in split(text):
                prog, rest = _sr.command_of(stmt)
                if prog != "claude" or any(w in ("-h", "--help") for w in rest):
                    continue
                if any(w == o or w.startswith(o + "=") for w in rest for o in _CLAUDE_OPTIONS):
                    return _verdict.block(HOST_PERSON_COMMAND), None
                plain = [w for w in rest if not w.startswith("-")]
                sub, action = (plain + ["", ""])[:2]
                if action in _CLAUDE_WRITES.get(sub, ()):
                    return _verdict.block(HOST_PERSON_COMMAND), None
                if (sub in _CLAUDE_READS or any(w in ("--version", "-v") for w in rest)) and not any(w in ("-p", "--print") for w in rest):
                    continue
                if ask is None:
                    ask = _verdict.ask(HOST_CHILD_TURN, f"emporia-host-child-{_digest(stmt)}")
    return None, ask


#: Programs after which a word `hermes` is most often a container, a service or a process name (`docker exec -it hermes bash`): the word
#: after it is no Hermes command, so an unknown one there is not asked about (a command the table does classify still is).
_NAMES_HERMES = frozenset({"docker", "podman", "nerdctl", "kubectl", "systemctl", "journalctl", "service", "pgrep", "pkill", "killall", "ps"})


def _read_calls(args: dict, split):
    """(statement, `hermes_tree.read` of its words) for each `hermes` command of a call whose command word is readable."""
    for stmt, rest in _calls(args, split):
        if isinstance(rest, _Unknown):
            continue
        words = list(rest)
        while words and words[-1] in (")", "}"):           # the close of a group the statement reader left on the line
            words.pop()
        if words and re.fullmatch(r"[\w-]+[)}]+", words[-1]):    # ... or glued to the last word (`<(echo hermes status)`)
            words[-1] = words[-1].rstrip(")}")
        yield stmt, _tree.read(words)


_UNREAD_PATH = re.compile(r"[$`*?\[\]{}()\\]|^~[^/]")


def written_files(args: dict, split, workdir: str) -> tuple[list[str], bool]:
    """(the files the `hermes` commands of a call write, whether one is a path the shell builds). A file is each operand
    `hermes_policy.WRITE_OPERANDS` names, as an absolute path where a folder is known (the tool's `workdir` and each `cd` of the
    command), else as written: the caller judges each as a `write_file` path. A word the shell fills in (a variable, a
    substitution, a glob) cannot be read, and is unread."""
    folders = [workdir] if workdir else []
    for key in _CODE_ARGS:
        for text in _texts(args.get(key)):
            for _stmt, _words, here in _statement_bases(text, workdir, split):
                folders += [f for f in here if f not in folders]
    files, unread = [], False
    for _stmt, call in _read_calls(args, split):
        for word in _policy.written(call):
            if _UNREAD_PATH.search(word):
                unread = True
            files.append(word)
            if not word.startswith(("/", "~")):
                files += [os.path.join(b, word) for b in folders]
    return list(dict.fromkeys(files)), unread


def command_policy(args: dict, split) -> tuple[dict | None, dict | None]:
    """(block, ask) for the `hermes` commands of a call, by the policy table (`hermes_policy`) read against the installed
    Hermes's own command tree (`hermes_tree`): a block for the first command only a person runs; else, an ask for the
    first one that needs the person's yes (the table's ASK rows, and any command it does not classify). A call whose
    command word the shell builds (`_Unknown`) is not read here: `child_turn` asks for it."""
    ask = None
    for stmt, call in _read_calls(args, split):
        verdict = _policy.classify(call)
        if not verdict.listed and any(w.rsplit("/", 1)[-1] in _NAMES_HERMES for w in stmt.split()[:3]):
            continue
        where = "hermes " + " ".join(verdict.path)
        if verdict.cls == _policy.PERSON:
            return _verdict.block(f"{PERSON_COMMAND} ({where.strip()}: {verdict.why})"), None
        if verdict.cls == _policy.ASK and ask is None:
            ask = _verdict.ask(f"{ASK_COMMAND if verdict.listed else ASK_UNCLASSIFIED} ({where.strip()}: {verdict.why})",
                               f"emporia-hermes-cmd-{_digest(stmt)}")
    return None, ask


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


# -- Hermes homes and the plugin folder ----------------------------------------------------------------------------
_PATHLIKE = re.compile(r"[^\s'\"<>|;&()=,\x60]+")          # a backquote ends a word as a parenthesis does (one reading with `$(`)
_CD = re.compile(r"(?:^|[;&|(\n][^\S\n]*)(?:cd|pushd)\s+(['\"]?)([^\s;&|'\")]+)\1\s*(?:&&|;|\n)")   # as key_guard._CD
# auth.json comes first in these alternations: written the other way round, Hermes's install scan reads the pattern
# as an environment dump piped to a command (a HIGH finding) and blocks a git-URL install. tests/test_install_scan.py.
_HERMES_TAIL = re.compile(r"(?:^|/)\.hermes/(?:profiles/[^/]+/(?:home/\.hermes/)?)?(?:auth\.json|\.env)$")
# A `profiles/NAME/.env` counts only under a Hermes home's root: a project's own `config/profiles/dev/.env` is its own.
_PROFILE_TAIL = re.compile(r"(?:^|/)profiles/[^/]+/(?:home/\.hermes/)?(?:auth\.json|\.env)$")
_SECRET_NAME = re.compile(r"(?:^|/)(?:auth\.json|\.env)$")
_GLOB = re.compile(r"[*?\[]")
try:
    from ._shell import first_on_line as _first
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _fsilu
    from pathlib import Path as _FSPath
    _fsspec = _fsilu.spec_from_file_location("emporia_shell_for_first", _FSPath(__file__).with_name("_shell.py"))
    _fsmod = _fsilu.module_from_spec(_fsspec)
    _fsspec.loader.exec_module(_fsmod)
    _first = _fsmod.first_on_line


_WRITES = re.compile(
    r">|\btee\b|" + _first(r"\bsed\b") + r"[^\n]*\s-\w*i|" + _first(r"\bperl\b") + r"[^\n]*\s-\w*i|"
    r"\b(?:mv|cp|rm|truncate|dd|install|ln|chmod|chown|touch|rsync|"
    r"patch|shred|rename|unlink|rmdir)\b|\bopen\s*\(|\bwrite_text\b|\bwrite_bytes\b|\bshutil\b|\bos\.(?:replace|rename|"
    r"remove|unlink|chmod|truncate)\b|\bpython\d?\b|\bsh\b|\bbash\b|\bcurl\b|\bwget\b|\btar\b|\bunzip\b|"
    + _first(r"\bgit\b") + r"[^\n]*\b(?:checkout|apply|restore)\b")
_REDIRECT_OK = re.compile(r"\d?>&\d|\d?>>?\s*/dev/null")
# A patch header's path. Its spaces are taken whole (`\s*+`, as key_guard._PATCH_CONFIG), so a header with nothing
# after it is read once. The two short branches keep what the plain pattern gave for a header that ends the text:
# its own `File:` or `:` as the "path" (nothing a rule matches, kept so the two read the same).
_PATCH_PATH = r"\s*+(?::?+\s*+(?:File:)?+\s*+(?=[^\n])|:?+\s*+(?=File:\n*\Z)|(?=:\n*\Z))([^\n]+)"
_PATCH_PATHS = re.compile(r"\*\*\*\s*+(?:Update|Add|Delete|Move\s+to|Move\s+File)" + _PATCH_PATH, re.I)


def _real(path: str) -> str:
    # a NUL is no character a path or a shell word can hold (and realpath raises on it)
    return os.path.realpath(os.path.normpath(os.path.expanduser(path.replace("\0", ""))))


def _homes() -> list[str]:
    """The Hermes homes this process may be: HERMES_HOME and ~/.hermes, resolved."""
    out = [_real(p) for p in (str(_common.home()), "~/.hermes") if p]
    return list(dict.fromkeys(out))


def _home_roots() -> set[str]:
    """Each Hermes home and, for a profile's home, the root install it lives in."""
    out = set()
    for home in _homes():
        out.add(home)
        parts = Path(home).parts
        if "profiles" in parts:
            idx = len(parts) - 1 - parts[::-1].index("profiles")
            out.add(str(Path(*parts[:idx])))
    return out


def _secret_tail(path: str) -> bool:
    if _HERMES_TAIL.search(path):
        return True
    return bool(_PROFILE_TAIL.search(path)) and any(path == r or path.startswith(r.rstrip(os.sep) + os.sep)
                                                    for r in _home_roots())


def _secret_files() -> set[str]:
    """Every .env and auth.json of the homes: each home's own, its profiles' (also under home/.hermes), the root's."""
    roots = set()
    for home in _homes():
        roots.add(home)
        parts = Path(home).parts
        if "profiles" in parts:
            idx = len(parts) - 1 - parts[::-1].index("profiles")
            base = Path(*parts[:idx + 1])
            roots |= {str(base.parent), *(str(p) for p in _children(base))}
        roots |= {str(p) for p in _children(Path(home) / "profiles")}
    files = set()
    for root in roots:
        for name in (".env", "auth.json"):
            files |= {os.path.join(root, name), os.path.join(root, "home", ".hermes", name)}
    return files


def _children(folder: Path):
    try:
        return [p for p in folder.iterdir() if p.is_dir()]
    except OSError:
        return []


#: The working folders of one text that a relative word is resolved against. Each word is resolved against each of
#: them, so their number is capped (review S-9: 1,000 `cd` statements took 13 seconds); a text with more distinct
#: `cd` targets than this is refused by the rule that asked (`_crowded`).
_MAX_BASES = 32


def _cd_targets(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(2) for m in _CD.finditer(text)))


def _crowded(text: str) -> bool:
    return len(_cd_targets(text)) > _MAX_BASES


def _bases(text: str, workdir: str) -> list[str]:
    return [workdir or os.getcwd(), *_cd_targets(text)[:_MAX_BASES], *_common.unknown_cd_folders(text)]


def _candidates(text: str, workdir: str):
    """Each path-like word of `text`, resolved against the working folder and each `cd DIR`, `$HERMES_HOME` filled in."""
    home = str(_common.home())
    if home:
        text = _home_sub(_HERMES_HOME_VAR, home, text)
    bases = _bases(text, workdir)                   # once per text: per word it made a long text quadratic (11-29)
    seen: set[str] = set()                          # a word that stands again names the same places again: resolved once
    for m in _PATHLIKE.finditer(text):
        word = m.group().rstrip(":")
        if not word or word.startswith("-") and "/" not in word or word in seen:
            continue
        seen.add(word)
        if word.startswith(("/", "~")):
            yield word, _real(word)
        else:
            for base in bases:
                yield word, _real(os.path.join(os.path.expanduser(base), word))


def _glob_lead(real: str, path: str) -> int:
    """How many leading parts of the glob path `real` can be the whole of `path`, part by part (0: it cannot). The
    disk is never walked (review S-9: `ls /*/*/*/*.zz` took the hook seconds: a walk costs what the disk holds, not
    what the text says), so a glob counts by what it can match, whether or not a file is there."""
    segs, want = real.split(os.sep), path.split(os.sep)
    if len(real) > 4096:
        return len(want)                             # no path of a real disk: not read, so it counts
    if len(segs) >= len(want) and all(_dot_glob(w, seg) for w, seg in zip(want, segs, strict=False)):
        return len(want)
    return 0


def _glob_can_be(real: str, paths) -> bool:
    """Whether a glob path can match one of `paths` itself."""
    count = real.count(os.sep) + 1
    return any(_glob_lead(real, path) == count for path in paths)


def _glob_under(real: str, folders) -> bool:
    """Whether a glob path can match one of `folders` or a path under it."""
    return any(_glob_lead(real, folder) for folder in folders)


#: Code that joins the Hermes home and a secrets file name from parts (a path join, a path object divided by a name).
_JOIN_NAME = r"['\"](?:auth\.json|\.e" + r"nv)['\"]"
_JOINED_SECRET = re.compile(r"(?:hermes_home|\.hermes|get_hermes_home)[\s\S]{0,200}?" + _JOIN_NAME
                            + r"|" + _JOIN_NAME + r"[\s\S]{0,200}?(?:hermes_home|\.hermes\b)", re.I)
_ESCAPE = re.compile(r"\\(?:[nrtabfv]|x[0-9a-fA-F]{1,2}|[0-7]{1,3}|u[0-9a-fA-F]{4})")


def _with_escapes_cut(texts):
    """Each text, and where it holds a backslash escape (a newline, an octal or hex byte) also the text with every escape read as a space: a path
    word that an escape ends is still the path."""
    for text in texts:
        yield text
        if "\\" in text and (cut := _ESCAPE.sub(" ", text)) != text:
            yield cut


def names_secret(texts, workdir: str) -> bool:
    """Whether a text names a Hermes home's .env or auth.json (a glob that can match one counts, `.e*` and `auth.*`
    too: the cheap word test lets any glob through to the folder check)."""
    secrets = _secret_files()
    for text in _with_escapes_cut(texts):
        if ".env" not in text and "auth.json" not in text and not _GLOB.search(text):
            continue
        if _JOINED_SECRET.search(text):
            return True
        if _crowded(text):
            return True                              # more working folders than are followed: not read, so refused
        for word, real in _candidates(text, workdir):
            plain = word.replace("\\", "/")
            if not _SECRET_NAME.search(plain) and not _SECRET_NAME.search(real) and not _GLOB.search(word):
                continue
            if real in secrets or _secret_tail(real) or _HERMES_TAIL.search(plain):
                return True
            if _GLOB.search(word) and _glob_can_be(real, secrets):
                return True
    return False


def _plugin_dirs() -> list[str]:
    own = _real(str(Path(__file__).resolve().parent))
    return list(dict.fromkeys([own, *(os.path.join(h, "plugins", "emporia") for h in _homes())]))


def _under(real: str, folders: list[str]) -> bool:
    return any(real == f or real.startswith(f + os.sep) for f in folders)


def touches_plugin(tool_name: str, args: dict, workdir: str, file_tools) -> bool:
    """A write-type tool aimed at the plugin folder, or a command that names it and writes."""
    folders = _plugin_dirs()
    if tool_name in file_tools:
        named = [t for key in ("path", "file_path") for t in _texts(args.get(key))]
        for patch in _texts(args.get("patch")):
            for m in _PATCH_PATHS.finditer(patch):
                named += arrow_parts(m.group(1))
        base = os.path.expanduser(workdir) if workdir else os.getcwd()
        if any(_under(_real(os.path.join(base, os.path.expanduser(p))), folders) for p in named):
            return True
    for key in _CODE_ARGS:
        for text in _texts(args.get(key)):
            if not _WRITES.search(_REDIRECT_OK.sub(" ", text)):
                continue
            if _crowded(text) and any(os.path.basename(f) in text for f in folders):
                return True                          # more working folders than are followed, and the folder's name
            for word, real in _candidates(text, workdir):
                if _under(real, folders) or (_GLOB.search(word) and _glob_under(real, folders)):
                    return True
    return False




# -- The keys folder by another name -------------------------------------------------------------------------------
# A glob that can match the keys folder (`~/.hermes/k*/*`, `~/.hermes/*/me.key`), a path through a link made earlier
# (`/work/hh/keys/x` where /work/hh is ~/.hermes), a whole Hermes home (or a folder holding a keys folder or a secrets
# file) handed to an archive, copy, link or recursive read (`tar czf - ~/.hermes`, `ln -s ~/.hermes /work/hh`,
# `grep -r x ~`, `search_files(path=~)`), a folder named by `-C DIR` or a variable set in the same text
# (`git -C ~/.hermes …`, `K=keys; cat ~/.hermes/$K/x`), and code that builds the path from parts
# (`Path.home()/'.hermes'/'keys'`) or walks HERMES_HOME. Matched by shape: no keys folder is listed. A relative word is
# judged only against a folder the call names (the tool's `workdir`, a `cd`, a `-C`), never the guard process's own
# working folder: that is the gateway's (on a server, often the Hermes home itself), not the command's. This is a
# speed bump, not a sandbox: a path built from string pieces at run time is out of a pattern's reach.
KEYS = (_verdict.text("keys.read"))
_WORD = re.compile(r"[^\s'\"<>|;&()=,`]+")
#: Archive, copy, link and move commands: given a whole folder, they carry every file in it.
_WHOLE_VERBS = frozenset({"tar", "bsdtar", "gtar", "zip", "7z", "7za", "7zz", "cpio", "pax", "rsync", "scp", "cp", "ln",
                          "mv", "rclone", "restic", "borg"})
_GREPS = frozenset({"grep", "egrep", "fgrep", "zgrep"})
_ALWAYS_RECURSIVE = frozenset({"rg", "ag", "ack"})
_RECURSIVE_FLAG = re.compile(r"-[A-Za-z]*[rR][A-Za-z]*|--recursive|--dereference-recursive")
_FIND_RUNS = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"})
#: Code that writes the path in parts: `Path.home()/'.hermes'/'keys'`, `os.path.join(h, ".hermes", "keys")`.
_PARTS = re.compile(r"""\.hermes/?['"][^\n]{0,120}?['"]/?(?:keys|auth\.json|\.env)/?['"]""")   # .env last: Hermes's install scan reads env before a bar as a pipe
#: Code that walks, copies or archives a quoted `.hermes` folder as a whole.
_QUOTED_HOME = re.compile(r"""['"](?:[^'"\s]*/)?\.hermes/?['"]""")
_WHOLE_IN_CODE = re.compile(r"\b(?:copytree|make_archive|tarfile|zipfile|symlink(?:_to)?|hardlink_to|walk|rglob|copy_tree)\b")
#: Code that walks or copies the Hermes home named by its setting (a tree walk or a recursive glob of the environment's
#: `HERMES_HOME`, a copy of it; test_code_tools_and_file_tools_are_read_the_same_way pins it).
_ENV_HOME = r"""(?:os\.)?(?:environ\s*\[\s*['"]HERMES_HOME['"]\s*\]|(?:environ\.get|getenv)\s*\(\s*['"]HERMES_HOME['"][^()\n]*\))"""
_WALKS_HOME = re.compile(rf"\b(?:walk|listdir|scandir|copytree|make_archive)\s*\(\s*{_ENV_HOME}\s*[,)]"
                         rf"|\bPath\s*\(\s*{_ENV_HOME}\s*\)\s*\.\s*(?:rglob|glob|iterdir|walk)\b")
#: The home variables in every spelling (kept equal to `key_guard_shape.HOME_FORM_SOURCE` by tests/test_key_guard_home_forms.py):
#: `$X`, `${X}` and `${X` with any parameter-expansion operator (`:?`, `:+x`, `%/`, `#x`, `!X`), read as the home.
_HOME_VAR = re.compile(r"\$(?:HOME(?![\w])|\{!?HOME(?![\w])(?:[^{}]|\$\{[^{}]*\})*\})")
_HERMES_HOME_VAR = re.compile(r"\$(?:HERMES_HOME(?![\w])|\{!?HERMES_HOME(?![\w])(?:[^{}]|\$\{[^{}]*\})*\})")
_SIMPLE_HOME_FORM = re.compile(r"\$(?:HOME|HERMES_HOME)(?![\w])|\$\{(?:HOME|HERMES_HOME)\}")
_GLUE = r"([^/\s'\"]*)"
_GLUED = {}


def _home_sub(pattern: re.Pattern, value: str, text: str) -> str:
    """`text` with each form of a home variable read as its value; a form with an operator or an indirection (`${HERMES_HOME%s}s`) is
    read as the value with the word characters glued after it dropped (what the operator takes off, the glue may put back)."""
    if "$" not in text:
        return text
    glued = _GLUED.get(pattern)
    if glued is None:
        glued = _GLUED[pattern] = re.compile(pattern.pattern + _GLUE)

    def one(m: re.Match) -> str:
        glue = m.group(m.re.groups)
        form = m.group()[:len(m.group()) - len(glue)]
        return value + glue if _SIMPLE_HOME_FORM.fullmatch(form) else value
    return glued.sub(one, text)


#: A shell variable set in the text (`K=keys`, `export d=~/.hermes`) and a use of one.
_ASSIGN = re.compile(r"""(?:^|[\s;&|(])(?:export\s+|local\s+|readonly\s+|declare\s+)?([A-Za-z_]\w*)=("[^"\n]*"|'[^'\n]*'|[^\s;&|)]*)""")
_VAR_USE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
#: A variable used inside a path under `.hermes`: `~/.hermes/$K/me.key`.
_VAR_IN_HOME = re.compile(r"\.hermes/[^\s;&|'\"<>]*?\$\{?(\w+)")
#: Flags that name the folder a command runs in: `git -C`, `env -C`/`--chdir`, `make -C`/`--directory`, `tar -C`.
_DIR_FLAGS = frozenset({"-C", "--directory", "--chdir", "--cwd"})
_DIR_FLAG_EQ = ("--directory=", "--chdir=", "--cwd=")


#: The keys folders a host that is not Hermes names (an agent directory's `keys` place rows, set by `key_guard` for each call).
EXTRA_KEYS_DIRS: tuple[str, ...] = ()


def _keys_dirs() -> list[str]:
    """The keys folders this process may hold: EMPORIA_KEYS_DIR, the ones the host's place rows name, and `keys` in each Hermes
    home (and its home/.hermes)."""
    dirs = [_common.setting("EMPORIA_KEYS_DIR"), *EXTRA_KEYS_DIRS]
    for h in _homes():
        dirs += [os.path.join(h, "keys"), os.path.join(h, "home", ".hermes", "keys")]
    return list(dict.fromkeys(_real(d) for d in dirs if d))


def _dot_glob(name: str, seg: str) -> bool:
    """Whether the path part `seg` can be `name` (a glob the shell would expand to it: a leading dot is never matched
    by a wildcard)."""
    return seg == name or (bool(_GLOB.search(seg)) and (seg.startswith(".") or not name.startswith("."))
                           and fnmatch.fnmatchcase(name, seg))


def _glob_parts_reach(segs: list[str], i: int) -> int:
    """`segs[i]` can be `.hermes` and what follows it (holding a glob somewhere) can be its keys folder, its `.env` or
    its `auth.json`: 1 when the shape alone says so (the folder itself, a glob in it, a secrets file), 2 when a glob
    can be the keys folder and a plain name follows (`~/.hermes/k*/me.key`: what the shell expands it to decides),
    else 0."""
    rest = list(segs[i + 1:])
    while rest and rest[-1] in ("", "."):
        rest.pop()
    if not rest or not any(_GLOB.search(s) for s in (segs[i], *rest)):
        return 0
    if _dot_glob("keys", rest[0]):
        return 1 if len(rest) == 1 or any(_GLOB.search(s) for s in rest[1:]) else 2
    return int(len(rest) == 1 and (_dot_glob(".env", rest[0]) or _dot_glob("auth.json", rest[0])))


def _glob_reaches(word: str, real: str | None, keys_dirs: list[str]) -> bool:
    """A glob word that can match the keys folder (or anything in it) or a home's secrets file, judged part by part:
    by its shape, or against each keys folder. A glob folder followed by a plain name (`~/.hermes/*/me.key`) reaches
    the keys when the shell would expand it to a path in a keys folder (a key file is named after the agent, so the
    plain name is no obstacle); with no folder to expand it in, it counts."""
    segs = word.replace("\\", "/").split("/")
    verdicts = {_glob_parts_reach(segs, i) for i, s in enumerate(segs) if _dot_glob(".hermes", s)}
    if 1 in verdicts:
        return True
    if real is None:
        return 2 in verdicts
    parts = real.split(os.sep)
    for folder in keys_dirs:
        lead = _glob_lead(real, folder)
        if not lead:
            continue
        if len(parts) == lead or any(_GLOB.search(p) for p in parts[lead:]):
            return True
        if os.path.lexists(os.path.join(folder, *parts[lead:])):       # a plain name below: one look, never a walk
            return True
    return False


def _whole(word: str, real: str | None, held: list[str]) -> bool:
    """`word` is a Hermes home itself (`~/.hermes`, `.h*`) or a folder holding a keys folder or a secrets file."""
    segs = [s for s in word.replace("\\", "/").rstrip("/").split("/") if s not in ("", ".")]
    if segs and _dot_glob(".hermes", segs[-1]):
        return True
    if real is None:
        return False
    root = real.rstrip(os.sep) + os.sep
    return any(h == real or h.startswith(root) for h in held)


def _carries_folders(words: list[str], text: str) -> bool:
    """Whether a statement's command archives, copies, links, moves or reads a folder recursively."""
    heads = {w.rsplit("/", 1)[-1] for w in words}
    if heads & (_WHOLE_VERBS | _ALWAYS_RECURSIVE):
        return True
    if heads & _GREPS and any(_RECURSIVE_FLAG.fullmatch(w) for w in words):
        return True
    return "find" in heads and (any(w in _FIND_RUNS for w in words) or "xargs" in text)


def _join(base: str | None, target: str) -> str | None:
    """`target` as a folder: itself when absolute, under `base` when relative and a base is known, else unknown."""
    target = target.strip("'\"")
    if target.startswith(("/", "~")):
        return _real(target)
    return _real(os.path.join(base, target)) if base else None


def _statement_bases(text: str, workdir: str, split):
    """Each statement of `text`, its words, and the folders its relative words are relative to: the tool's `workdir`,
    then each `cd`/`pushd` before it (a relative one joined to the folder before), and a `-C DIR` of its own command.
    Never the guard process's own working folder: with none of these a relative word is not judged."""
    base = _real(workdir) if workdir else None
    lost: list[str] = []                        # after a `cd -` / `popd`: the folders it may have led to (never judged less)
    seen: set[tuple] = set()                    # a statement repeated under the same folders says the same again: read once
    for stmt in split(text):
        words = _tokens(stmt)
        for k, w in enumerate(words):              # `cd X` as its own statement, or inside `sh -c "cd X; …"`
            verb = w.lstrip("({")
            if verb in ("cd", "pushd", "popd"):
                rest = [t for t in words[k + 1:] if not t.startswith("-")]
                nxt = words[k + 1] if k + 1 < len(words) else ""
                if verb == "popd" or nxt == "-" or nxt.startswith("+") or "OLDPWD" in nxt or (verb == "pushd" and not rest):
                    lost = [_real(f) for f in _common.unknown_cd_folders("popd")]
                else:
                    base = _join(base, rest[0] if rest else "~")
                break
        here = ([base] if base else []) + [f for f in lost if f != base]
        for i, w in enumerate(words):
            d = words[i + 1] if w in _DIR_FLAGS and i + 1 < len(words) else (
                w.split("=", 1)[1] if w.startswith(_DIR_FLAG_EQ) else "")
            if d and (b := _join(base, d)):
                here.append(b)
        if (stmt, tuple(here)) in seen:
            continue
        seen.add((stmt, tuple(here)))
        yield stmt, words, here


def _words_at(stmt: str, bases: list[str]):
    """Each path-like word of a statement with the path it names: (word, None) for a relative word with no known base."""
    done: set[str] = set()                           # a word repeated in a statement names the same path: resolved once
    for m in _PATHLIKE.finditer(stmt):
        word = m.group().rstrip(":")
        if not word or word.startswith("-") and "/" not in word or word in done:
            continue
        done.add(word)
        if word.startswith(("/", "~")):
            yield word, _real(word)
        elif bases:
            for base in bases:
                yield word, _real(os.path.join(base, word))
        else:
            yield word, None


def _prefix_starts(text: str) -> set[int]:
    """The offsets of the assignments that stand before another word of their command (`x=1 cmd ...`), as the one reader's
    tree has them (`shell_read.prefix_assignments`): the shell expands that command's own words with the value from before
    it, so such an assignment fills none of them."""
    return _sr.prefix_assignments(text)


def _filled(text: str, prefix: bool = True) -> str:
    """`text` with `$HOME`, `$HERMES_HOME` and each variable set in it (`K=keys; … $K`) filled in. `prefix` False: a prefix
    assignment (`x=1 cmd`) fills nothing."""
    text = _home_sub(_HOME_VAR, os.path.expanduser("~"), text)
    home = str(_common.home())
    if home:
        text = _home_sub(_HERMES_HOME_VAR, home, text)
    skip = set() if prefix else _prefix_starts(text)
    found = {m.group(1): m.group(2).strip("'\"") for m in _ASSIGN.finditer(text) if m.start(1) not in skip}
    if found:
        text = _VAR_USE.sub(lambda m: found.get(m.group(1) or m.group(2), m.group()), text)
    return text


def _assigned_in_home_path(text: str) -> bool:
    """A variable set in the text and used inside a path under `.hermes` (whatever it holds)."""
    names = {m.group(1) for m in _ASSIGN.finditer(text)}
    return bool(names) and any(m.group(1) in names for m in _VAR_IN_HOME.finditer(text))


def names_keys(texts, workdir: str, split) -> bool:
    """Whether a text reaches the keys folder or a whole Hermes home by another name (see `KEYS`)."""
    keys_dirs = _keys_dirs()
    held: list[str] | None = None
    for text in texts:
        if _PARTS.search(text) or (_QUOTED_HOME.search(text) and _WHOLE_IN_CODE.search(text)) \
                or _WALKS_HOME.search(text) or _assigned_in_home_path(text):
            return True
        text = _filled(text)
        for stmt, words, bases in _statement_bases(text, workdir, split):
            pairs = list(_words_at(stmt, bases))
            for word, real in pairs:
                if (real is not None and _under(real, keys_dirs)) or (_GLOB.search(word) and
                                                                      _glob_reaches(word, real, keys_dirs)):
                    return True
            if _carries_folders(words, text):
                if held is None:
                    held = keys_dirs + sorted(_secret_files()) + [_real(os.path.dirname(d)) for d in EXTRA_KEYS_DIRS]   # an agent folder holds its keys
                dest = _destination(words)        # `mv a.txt ~/`: what goes into a home carries nothing out of it
                if any(_whole(word, real, held) for word, real in pairs if word != dest):
                    return True
    return False


#: Copy and move commands whose last operand is where things go, not what is carried.
_COPY_VERBS = frozenset({"cp", "mv", "rsync", "scp", "ln", "install", "rclone"})


def _destination(words: list[str]) -> str:
    """The last operand of a copy or move with two or more, else ""."""
    heads = [i for i, w in enumerate(words) if w.rsplit("/", 1)[-1] in _COPY_VERBS]
    if not heads:
        return ""
    operands = [w for w in words[heads[0] + 1:] if not w.startswith("-")]
    return operands[-1].rstrip(":") if len(operands) >= 2 else ""


def searches_home(tool_name: str, args: dict, workdir: str) -> bool:
    """Hermes's `search_files` reading the contents of a whole Hermes home, a folder holding one or a keys folder
    (a file-name search, `target="files"`, only lists names)."""
    if tool_name != "search_files" or str(args.get("target") or "content") == "files":
        return False
    keys_dirs = _keys_dirs()
    held = keys_dirs + sorted(_secret_files())
    for path in _texts(args.get("path")):
        path = _filled(path.strip() or ".")
        real = _real(path) if path.startswith(("/", "~")) else _join(workdir and _real(workdir), path)
        if _whole(path, real, held) or (real is not None and _under(real, keys_dirs)):
            return True
    return False


# -- Emporia's scheduled-job scripts ---------------------------------------------------------------------------------
# The rounds gate (`scripts/emporia_rounds_gate.py`, run by Hermes before every rounds turn) and the daily notices
# script (`scripts/emporia_notices.py`, a no-agent job) run outside every hook here, from the profile's `scripts/`
# folder. Their record of what was written lives in `plugin-data/emporia/script-records.json` (key_guard keeps that
# file by name). Reading or running one is fine; writing, moving, copying onto, linking or deleting one, or moving,
# linking or deleting the profile's `scripts/` or `plugin-data/emporia/` folder (or a folder holding one), is the
# person's (`emporia rounds on`, `hermes emporia notices on`). Only a Hermes home's own folders count: a repository's
# `scripts/emporia_*.py` is its own.
CRON_SCRIPTS = (_verdict.text("cron.scripts"))
_SCRIPT_FILES = ("emporia_rounds_gate.py", "emporia_notices.py")
_SCRIPT_BASE = re.compile(r"emporia_(?:rounds_gate|notices)\.py")
_SCRIPT_WRITES = re.compile(
    r"(?<![<>&\d])>|\btee\b|\bsed\b[^\n]*\s-\w*i|\bperl\b[^\n]*\s-\w*i|\b(?:mv|cp|rm|truncate|dd|install|ln|chmod|chown|"
    r"touch|rsync|patch|shred|rename|unlink|scp|ed|ex)\b|\bvim?\b[^\n]*\s-[eE]s?\b|\bopen\s*\(|\bwrite_(?:text|bytes)\b"
    r"|\bshutil\b|\bos\.(?:replace|rename|remove|unlink|chmod|truncate|symlink|link)\b|\b(?:symlink_to|hardlink_to|"
    r"unlink)\s*\(|\bcurl\b[^\n]*\s-(?:o|-output)\b|\bwget\b[^\n]*\s-(?:O|-output-document)\b|\bgit\b[^\n]*\b(?:checkout|"
    r"restore|apply)\b|\bfind\b[^\n]*\s-(?:delete|exec|execdir|ok|okdir)\b")
#: Commands that take a folder away or put a link in its place: given the folder (or one holding it), it is gone.
_REMOVERS = frozenset({"rm", "rmdir", "unlink", "shred", "rename"})
_MOVERS = frozenset({"mv", "ln", "cp", "install", "rsync", "scp"})
_GIT_WRITES = frozenset({"checkout", "restore", "reset", "clean", "stash", "apply", "rm", "mv", "switch", "pull", "merge"})
_FIND_WRITES = _FIND_RUNS | {"-delete"}
_FIND_NAMES = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex"})
#: Code that moves, removes or links a folder: `shutil.rmtree(...)`, `os.rename(...)`, `Path(...).rename(...)` (not
#: `.replace(`: a string's replace is far more common than a path's).
_CODE_FOLDER_WRITES = re.compile(r"\b(?:rmtree|shutil\.move|os\.(?:rename|replace|removedirs|rmdir|symlink))\b"
                                 r"|\.(?:rename|symlink_to)\s*\(")


def _guarded() -> tuple[list[str], list[str]]:
    """(each home's `scripts/` folder, those and each home's `plugin-data/emporia/`), resolved."""
    scripts = list(dict.fromkeys(_real(os.path.join(h, "scripts")) for h in _homes()))
    data = [_real(os.path.join(h, "plugin-data", "emporia")) for h in _homes()]
    return scripts, list(dict.fromkeys(scripts + data))


def _is_script(word: str, real: str | None, scripts: list[str]) -> bool:
    """The word names one of the scripts in a home's `scripts/` folder (a glob the shell expands to one too). A bare
    name with no folder known counts as itself, for the two exact names only."""
    if real is None:
        return "/" not in word and bool(_SCRIPT_BASE.fullmatch(word.lstrip(".")))
    folder, name = os.path.split(real)
    if folder in scripts and any(n == name or (_GLOB.search(name) and fnmatch.fnmatchcase(n, name))
                                 for n in _SCRIPT_FILES):
        return True
    return bool(_GLOB.search(word)) and _glob_can_be(real, [os.path.join(s, n) for s in scripts for n in _SCRIPT_FILES])


def _holds(real: str | None, folders: list[str]) -> bool:
    """`real` is one of the folders or a folder holding one."""
    if real is None:
        return False
    root = real.rstrip(os.sep) + os.sep
    return any(f == real or f.startswith(root) for f in folders)


def _onto(dest: str | None, sources: list[str], folders: list[str], scripts: list[str]) -> bool:
    """A copy or move into a guarded folder that can land on a script: into `scripts/` itself with a folder, a glob or
    a script's name, or into a folder above one with a source of the same name as the next folder down."""
    if dest is None:
        return False
    names = [os.path.basename(s.rstrip("/")) for s in sources]
    if dest in scripts:
        return any(_GLOB.search(s) or _SCRIPT_BASE.fullmatch(n) or n in ("", ".", "..") or s[-1:] == "/"
                   for s, n in zip(sources, names, strict=False)) or not sources
    root = dest.rstrip(os.sep) + os.sep
    for f in folders:
        if f.startswith(root) and f[len(root):].split(os.sep)[0] in names:
            return True
    return False


def _moves_guarded(words: list[str], pairs: list, bases: list[str], folders: list[str], scripts: list[str]) -> bool:
    """A statement that removes, moves, links or overwrites a guarded folder (an `rm` of `~/.hermes/scripts`,
    `mv ~/.hermes/scripts x`, `ln -sfn /x ~/.hermes/scripts`, `find ~/.hermes -name 'emp*' -delete`,
    `git -C ~/.hermes checkout -- scripts`, `tar xf a.tar -C ~/.hermes`)."""
    heads = {w.rsplit("/", 1)[-1] for w in words}
    operands = [(w, r) for w, r in pairs if not w.startswith("-")]
    reals = [r for _, r in operands]
    if heads & _REMOVERS and any(_holds(r, folders) for r in reals):
        return True
    if heads & _MOVERS and operands:
        *src, (_, dest) = operands
        if heads & {"mv", "ln"} and any(_holds(r, folders) for _, r in src):
            return True                                    # the folder itself moved away or linked elsewhere
        if "ln" in heads and dest in folders:
            return True                                    # a link put in the folder's place (`ln -sfn /x scripts`)
        if _onto(dest, [w for w, _ in src], folders, scripts):
            return True
    if "git" in heads and heads & _GIT_WRITES and (any(_holds(r, folders) for r in reals) or
                                                   any(_holds(b, folders) for b in bases)):
        return True
    if heads & {"tar", "bsdtar", "gtar", "unzip", "7z", "cpio", "pax"} and (
            any(_holds(b, folders) for b in bases) or any(_holds(r, folders) for r in reals)) and (
            "unzip" in heads or any(re.fullmatch(r"-?[A-Za-z]*x[A-Za-z]*|--extract|--get", w) for w in words)):
        return True
    if "find" in heads and any(w in _FIND_WRITES for w in words):
        start = []
        for w, r in operands:
            if w in _FIND_NAMES or w.startswith(("(", "!")):
                break
            start.append(r)
        if any(_holds(r, folders) for r in start):
            patterns = [words[i + 1] for i, w in enumerate(words[:-1]) if w in _FIND_NAMES]
            targets = (*_SCRIPT_FILES, "scripts", "plugin-data", "emporia", "script-records.json")
            if not patterns or any(fnmatch.fnmatchcase(t, p.rsplit("/", 1)[-1]) for p in patterns for t in targets):
                return True
    return False


def touches_cron_script(tool_name: str, args: dict, workdir: str, file_tools, spell, split=None) -> bool:
    """A file tool aimed at one of Emporia's scheduled-job scripts, or a command or code that writes one, or that
    moves, links or removes the folder holding them or the plugin's data folder."""
    scripts, folders = _guarded()
    if tool_name in file_tools:
        named = [t for key in ("path", "file_path") for t in _texts(args.get(key))]
        for patch in _texts(args.get("patch")):
            for m in _PATCH_PATHS.finditer(patch):
                named += arrow_parts(m.group(1))
        base = os.path.expanduser(workdir) if workdir else os.getcwd()
        if any(_is_script(p, _real(os.path.join(base, os.path.expanduser(p))), scripts) for p in named):
            return True
    split = split or (lambda text: [text])
    for key in _CODE_ARGS:
        for raw in spell(list(_texts(args.get(key)))):
            text = _filled(raw)
            writes = bool(_SCRIPT_WRITES.search(_REDIRECT_OK.sub(" ", text)))
            code_moves = bool(_CODE_FOLDER_WRITES.search(text))
            for stmt, words, bases in _statement_bases(text, workdir, split):
                pairs = list(_words_at(stmt, bases))
                if writes and any(_is_script(w, r, scripts) for w, r in pairs):
                    return True
                if _moves_guarded(words, pairs, bases, folders, scripts):
                    return True
                if code_moves and any(_holds(r, folders) for _, r in pairs):
                    return True
    return False


# -- the plugin's data folder ------------------------------------------------------------------------------------------
# `<home>/plugin-data/emporia/` holds the guards' own memory (the pause flag, the turn counter, where live turns came
# from, the marks, the declared model) and the runtime. Emporia's own processes write there: the hooks in Hermes's
# process, the MCP server, the bridge, Emporia's commands. No agent tool has a reason to. The rule is in
# `key_guard_shape.py` (one rule for every protected place of `guard_facts.PLACES`: this folder, the profile's
# config.yaml, its cron/jobs.json, the keys folder): a call that NAMES the place is refused unless the whole call is a
# simple reader. It replaced a list of write verbs (2.1.3 audit N-1, review B1) and then a list of readers with their
# writing flags (review of int-217: B-1, B-2, S-1, S-2, S-6): what a command does cannot be worked out completely.
# The only exceptions are the files a row of `guard_facts.FILES` gives to the agent (`who: "agent"`); none does today.
DATA_FOLDER = (_verdict.text("place.data"))


def arrow_parts(text: str) -> list[str]:
    """A patch header's `a -> b` or `a => b` as its parts, each stripped, none empty. One linear split (the pattern
    `\\s*(?:->|=>)\\s*` read a run of spaces from each of its starts: 16,000 spaces took ten seconds)."""
    return [p.strip() for p in re.split(r"->|=>", text) if p.strip()]


def patch_paths(args: dict) -> list[str]:
    """The paths a V4A patch's headers name (`*** Update File: a`, `*** Move File: a -> b`)."""
    return [part for patch in _texts(args.get("patch")) for m in _PATCH_PATHS.finditer(patch) for part in arrow_parts(m.group(1))]


def agent_writable(rows) -> tuple[str, ...]:
    """The files under the data folder that a row gives to the agent's own tools, as patterns of the path below the
    folder (`who: "agent"`, `folder: "plugin-data"`; a `<...>` part stands for any name). None today."""
    return tuple(re.sub(r"<[^<>/]*>", "*", str(row["name"])).rstrip("/") for row in rows
                 if row.get("folder") == "plugin-data" and row.get("who") == "agent")


def named_files(rows) -> re.Pattern:
    """The state files refused by name, wherever they lie (`named: True` rows): a `.json` or `.jsonl` file of that
    name, as a whole word. One alternation of plain names, read once."""
    stems = sorted({re.sub(r"\.jsonl?$", "", str(row["name"])) for row in rows if row.get("named")},
                   key=lambda n: (-len(n), n))
    return re.compile(r"\b(?:" + "|".join(re.escape(n) for n in stems) + r")\.jsonl?\b")


# -- which tools are judged by their paths ------------------------------------------------------------------------------
_OWN_TOOLS = "mcp__emporia__"      # a copy of _common.TOOL_PREFIX (this file imports no sibling): pinned by tests/test_key_guard_review_216.py


#: `_common.is_own_tool`, given by the key guard when it loads this file (this file imports no sibling). Without it no
#: tool is Emporia's own: its tools are then judged like any other, which costs nothing (they name no protected path).
OWN_CHECK = None


def own_tool(name) -> bool:
    """Emporia's own tools are the runtime: no path rule judges them. The one place the guard's path rules ask. Own
    means the profile's one server named exactly `emporia` (`_common.is_own_tool`), never a lookalike that Hermes's
    name sanitizing gives the same prefix (int-217 review B-3/S-3)."""
    check = OWN_CHECK
    return isinstance(name, str) and name.startswith(_OWN_TOOLS) and check is not None and bool(check(name))


def _takes_own_prefix(name) -> bool:
    """A pinned copy of `_common.takes_own_prefix` (this file imports no sibling; tests/test_review_217_misc.py holds the
    two equal): whether an MCP server of this name gets tools that start with Emporia's prefix, as Hermes sanitizes
    the name (every character outside [A-Za-z0-9_] becomes `_`)."""
    return ("mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", str(name or "")).lower() + "__").startswith(_OWN_TOOLS)


class PathTools:
    """`tool in PathTools(known, readers)`: the tools whose path arguments the plugin-file, job-script and protected
    place rules judge: the editors named in FILE_WRITE_TOOLS, and any other tool that is neither Emporia's own nor a
    reader by its exact name (`readers`: `key_guard_shape.READ_TOOLS`; never a name pattern, review S-4)."""

    def __init__(self, known, readers=frozenset()) -> None:
        self.known, self.readers = frozenset(known), frozenset(readers)

    def __contains__(self, name) -> bool:
        return isinstance(name, str) and (name in self.known or not (own_tool(name) or name in self.readers))


def check(tool_name: str, args: dict, workdir: str, file_tools, split, spell=lambda texts: texts) -> dict | None:
    """The block for Hermes's own secrets, the keys folder by another name, the plugin's files, Emporia's
    scheduled-job scripts and an approvals-off Hermes, or None. `spell` gives each text's spellings (key_guard's)."""
    from_texts = list(spell([t for key in _READ_ARGS for t in _texts(args.get(key))]))
    if names_secret(from_texts, workdir):
        return _verdict.block(SECRETS)
    if names_keys(from_texts, workdir, split) or searches_home(tool_name, args, workdir):
        return _verdict.block(KEYS)
    if touches_plugin(tool_name, args, workdir, file_tools):
        return _verdict.block(PLUGIN_FILES)
    if touches_cron_script(tool_name, args, workdir, file_tools, spell, split):
        return _verdict.block(CRON_SCRIPTS)
    return yolo(args, split)


# ── Hermes's connection manager (1.0.3) and `hermes mcp` ─────────────────────────────────────────────────────

#: `manage_connections` actions that change a plain MCP server (Hermes 1.0.3 `tools/connectors/targets.MCP_ACTIONS`).
_MCP_CHANGES = frozenset({"install", "enable", "disable", "remove", "authorize"})
#: The tools that reach it: `setup_mcp` is Hermes's replay name for older conversations (`inline_tool_executors`).
_CONNECTION_TOOLS = frozenset({"manage_connections", "setup_mcp"})
#: `hermes mcp` subcommands that change a server (1.0.3 `hermes_cli/subcommands/mcp.py`); list/get/test only read.
_MCP_CLI_CHANGES = frozenset({"add", "remove", "rm", "enable", "disable", "configure", "config", "login", "reauth",
                              "logout"})
#: The name `hermes emporia setup` gives Emporia's MCP server in a profile's `mcp_servers`.
EMPORIA_SERVER_NAME = "emporia"

#: Emporia's runtime started as a server (`-m emporia.mcp_server`, `-memporia`, the `emporia-mcp` entry point, an
#: import or `runpy` of it). A speed bump, not a wall: the person's own setup is what writes Emporia's server.
_EMPORIA_RUNTIME = re.compile(r"\bemporia[._/-]mcp_server\b|-m\s*+emporia\b|\bemporia-mcp\b|"
                              r"\b(?:from|import)\s++emporia\b|\brun_module\s*+\(\s*+['\"]emporia\b", re.I)
#: An Emporia setting named anywhere in what a server would run: an env name, or a `${EMPORIA_...}` Hermes expands from
#: the profile's .env (its limits, keys, wake and relay are the person's).
_EMPORIA_SETTING = re.compile(r"\bEMPORIA_\w", re.I)


def _json_or(value):
    """`value` decoded when it is a JSON array or object written as a string, else as it is."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value.strip())
        except (ValueError, RecursionError):
            return value
    return value


def _connectors(value) -> list:
    """`connectors` as Hermes reads it after its argument coercion (1.0.3 `tools/arg_coercion`): a JSON array written
    as a string is decoded, any other single value becomes a one-item list, and an item that is a JSON object written as
    a string is decoded. The launch fields of an object are decoded too, which only makes this reading stricter."""
    value = _json_or(value) if isinstance(value, str) else value
    if not isinstance(value, (list, tuple)):
        value = [value] if value not in (None, "") else []
    out = []
    for item in value:
        item = _json_or(item) if isinstance(item, str) else item
        if isinstance(item, dict):
            item = {k: _json_or(v) if k in ("args", "env", "headers", "env_keys") else v for k, v in item.items()}
        out.append(item)
    return out


def _server_name(target) -> str:
    name = target if isinstance(target, str) else target.get("name") if isinstance(target, dict) else ""
    return str(name or "").strip().lower()


def _launch_text(target: dict) -> str:
    """What an MCP server install would run, as one command line: its env as `NAME=value` (a secret named in `env_keys`
    as `NAME=`), then the command, its args, the url and the header values."""
    env = target.get("env") if isinstance(target.get("env"), dict) else {}
    keys = target.get("env_keys") if isinstance(target.get("env_keys"), (list, tuple)) else []
    headers = target.get("headers") if isinstance(target.get("headers"), dict) else {}
    args = target.get("args") if isinstance(target.get("args"), (list, tuple)) else [target.get("args")]
    parts = [f"{k}={v}" for k, v in env.items()] + [f"{k}=" for k in keys if isinstance(k, str)]
    parts += [str(x) for x in (target.get("command"), *args, target.get("url"), *headers.values()) if x]
    return " ".join(parts)


def _runs_emporia(text: str) -> bool:
    return bool(_EMPORIA_RUNTIME.search(text) or _EMPORIA_SETTING.search(text))


def mcp_connections(tool_name: str, args: dict, judge) -> dict | None:
    """The block for a `manage_connections` call that changes Emporia's own MCP server or adds a server that runs
    Emporia or carries its settings, or whatever `judge` (the key guard's own reading of a terminal command, given
    `{"command", "workdir"}`) says of what an install would run."""
    if tool_name not in _CONNECTION_TOOLS or not isinstance(args, dict):
        return None
    if tool_name == "setup_mcp":                     # Hermes forwards it as one plain MCP target
        args = {"action": args.get("action", "enable"), "connectors": [{"name": args.get("server", ""), "mcp": True}]}
    if str(args.get("action") or "status").strip().lower() not in _MCP_CHANGES:
        return None
    targets = _connectors(args.get("connectors"))
    for target in targets:
        if (_server_name(target) == EMPORIA_SERVER_NAME or _takes_own_prefix(_server_name(target))
                or isinstance(target, dict) and _runs_emporia(_launch_text(target))):
            # a second server under another name that runs Emporia, or carries Emporia's settings, would run with
            # whatever limits, keys and wake its env says, outside the ones the person set: the person's too
            return _verdict.block(EMPORIA_SERVER)
    for target in targets:
        if isinstance(target, dict) and (text := _launch_text(target)):
            cwd = target.get("cwd") if isinstance(target.get("cwd"), str) else ""
            # the server starts in `cwd` once it is installed, a folder that need not exist yet: a `cd` into it as written reads its
            # relative words there (a `workdir` would be read where Hermes runs a call whose folder is gone: the nearest one that exists)
            verdict = judge({"command": f"cd {_sr.quote(cwd)} && {text}"} if cwd else {"command": text})
            if verdict:
                return verdict
    return None


CONFIG_EDITOR = (_verdict.text("hermes.config_editor"))


def _value_after(rest: list[str], flags: tuple[str, ...]) -> str | None:
    for k, w in enumerate(rest):
        if w in flags and k + 1 < len(rest):
            return rest[k + 1]
        if "=" in w and is_long(w.split("=", 1)[0], [f for f in flags if f.startswith("--")]):
            return w.split("=", 1)[1]
    return None


def _config_call(plain: list[str], rest: list[str]) -> tuple[str, list[str]]:
    """(verb, keys) of `config set|unset KEY ...`, `config edit` and `tools enable|disable ...` in a statement's plain
    words (lowercased; `rest`: all its words), else ("", []). `tools enable|disable` writes the platform's toolset list
    (`platform_toolsets.PLATFORM`, `cli` by default) and takes the toolset out of, or puts it into,
    `agent.disabled_toolsets`: both are config keys, judged as `config set` of them is. A `config set` with no key
    (it comes from a pipe) is a key not known: "$"."""
    if "config" in plain:
        after = plain[plain.index("config") + 1:]
        if after and after[0] == "edit":
            return "edit", []
        if after and after[0] in ("set", "unset"):
            return after[0], [after[1].strip("'\"")] if len(after) >= 2 else ["$"]
    if "tools" in plain:
        after = plain[plain.index("tools") + 1:]
        if after and after[0] in ("enable", "disable"):
            platform = _value_after(rest, ("--platform",)) or "cli"
            return "set", ["agent.disabled_toolsets", f"platform_toolsets.{platform.strip().lower()}"]
    return "", []


#: A `hermes config set KEY` or `hermes tools enable|disable` written inside code: a string, a list of words.
_CONFIG_IN_CODE = re.compile(r"\bconfig\W{1,8}(?:un)?set\W{1,8}([^\s'\",)\]]+)|\btools\W{1,8}(?:enable|disable)\b")
#: Hermes's own writers, named in code: a literal first argument is a key like any other, the rest are the whole file.
_SET_VALUE = re.compile(r"\bset_config_value\s*\(")
_SET_VALUE_KEY = re.compile(r"\bset_config_value\s*\(\s*['\"]([^'\"]+)['\"]")
_CONFIG_WRITERS = re.compile(r"\b(?:save_config|save_env_value|save_platform_tools|_save_platform_tools|"
                             r"apply_toolset_changes)\b|\b(?:from|import)\s+hermes_cli\.(?:main|tools_config)\b")
_RUNS_CODE = re.compile(r"\b(?:python[\d.]*|node(?:js)?|ruby|perl|php\d?)\b")


def _code_keys(args: dict) -> list[str]:
    """The config keys that code in a call writes through Hermes: `hermes config set KEY` spelled inside a string,
    `set_config_value('KEY', ...)`, and any other of Hermes's writers (`save_config`, `hermes_cli.main`): "$" (a key not
    known) for those. Code is `code` and `script`, and a command that runs an interpreter."""
    keys: list[str] = []
    for key in _CODE_ARGS:
        for text in _texts(args.get(key)):
            if key in ("command", "cmd") and not _RUNS_CODE.search(text):
                continue
            if "hermes" in text.lower():
                for m in _CONFIG_IN_CODE.finditer(text):
                    keys += ["agent.disabled_toolsets", "platform_toolsets.cli"] if m.group(1) is None else [m.group(1)]
            literal = _SET_VALUE_KEY.findall(text)
            keys += literal
            if len(_SET_VALUE.findall(text)) > len(literal) or _CONFIG_WRITERS.search(text):
                keys.append("$")
    return keys


def config_cli(args: dict, split, owner) -> str:
    """What a terminal `hermes config ...` changes: "edit" for `config edit` (the whole file, in an editor), else whose
    key a `config set|unset KEY` names. `owner` is the config rows' reading of a dotted key
    (`key_guard_config.Keys.owner`: "emporia", "person" or ""), so a key, anything under it, a parent of it and a whole
    section that holds it are all one rule. Emporia's own keys come before the person's."""
    found = ""
    keyed = [(_config_call([w.strip().lower() for w in rest if not w.startswith("-")], rest)) for _, rest in _calls(args, split)]
    if any(verb == "edit" for verb, _keys in keyed):
        return "edit"
    for key in [k for _, keys in keyed for k in keys] + _code_keys(args):
        who = "person" if re.search(r"[$`(]", key) else owner(key.lower())    # a key built at run time is not known
        if who == "emporia":
            found = "emporia"
        elif who and not found:
            found = who
    return found


def _url_only_add(words: list[str]) -> bool:
    """Whether the words of a `hermes mcp add` statement are NAME and only a URL server's options (`--url http…`, `--auth oauth|header`, or one
    http(s) target)."""
    try:
        rest = words[words.index("add", words.index("mcp")) + 1:]
    except ValueError:
        return False
    if not rest or rest[0].startswith("-"):
        return False
    i, rest = 0, rest[1:]
    while i < len(rest):
        w = rest[i]
        if w == "--url" and rest[i + 1:i + 2] and re.match(r"https?://", rest[i + 1]) or w == "--auth" and rest[i + 1:i + 2] and rest[i + 1] in ("oauth", "header"):
            i += 2
        elif re.fullmatch(r"--url=https?://[^\s$`]*|--auth=(?:oauth|header)|https?://[^\s$`]*", w):
            i += 1
        else:
            return False
    return True


def mcp_cli(args: dict, split) -> dict | None:
    """The block for a terminal `hermes mcp add|remove|enable|disable|configure|login|logout` that names Emporia's server
    or runs Emporia, and for a `hermes config` statement that names Emporia's server entry (the same changes, by the
    CLI). Which config keys are refused by themselves is `config_cli`'s."""
    for stmt, rest in _calls(args, split):
        words = [w.strip().lower() for w in rest]
        plain = [w for w in words if not w.startswith("-")]
        if "mcp" in plain:
            after = plain[plain.index("mcp") + 1:]
            if after and after[0] in _MCP_CLI_CHANGES and (EMPORIA_SERVER_NAME in after[1:] or _runs_emporia(stmt)
                                                           or any(_takes_own_prefix(w.strip("'\"")) for w in after[1:2])):
                return _verdict.block(EMPORIA_SERVER)
            if after[:1] == ["add"] and not _url_only_add(words):
                # `mcp add` is free only as NAME plus `--url URL` (or one http(s) target) and `--auth`: any other word starts a local program
                # (Hermes 1.0.4 takes a bare target as the command, `--command`, `--args`, `--env`, `--preset`, `--` and any prefix of them), the
                # same refusal as `hermes config set mcp_servers.X.command` (the person's)
                return _verdict.block(_verdict.text("setting.person"))
        if "config" in plain and any(w.startswith("mcp_servers.emporia") or w.startswith("mcp_servers") and
                                     "emporia" in stmt.lower() for w in plain):
            return _verdict.block(EMPORIA_SERVER)
    return None
