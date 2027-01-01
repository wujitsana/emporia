"""The rule functions of the key guard (design section 2): each takes what the resolver read and returns Findings. A rule never
returns an answer and never sees another rule's findings; verdict.combine is the only place an answer is made.

Step 4 holds the path rule (keys, secrets, the places of guard_facts.PLACES, the plugin's files, the scheduled-job scripts,
startup files, /proc/*/environ, ps e, key environment names, key loaders). The CLI rows, the setting rule, the internals and
the runtime rows are added to this file in the steps that follow.

Self-contained (the sibling modules only).
"""

from __future__ import annotations

import fnmatch
import functools
import json
import re
from pathlib import Path

try:
    from . import guard_calls as gc
    from . import guard_emporia_rows as rows
    from . import guard_facts as facts
    from . import guard_paths as gp
    from . import guard_programs as progs
    from . import hermes_policy as policy
    from . import hermes_tree as tree
    from . import shell_words as sw
    from . import verdict as v
except ImportError:                                           # loaded as bare files (the key guard's own loader)
    import importlib.util
    import pathlib
    import sys

    def _sibling(name: str):
        if name in sys.modules:
            return sys.modules[name]
        path = pathlib.Path(__file__).with_name(name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    gc, gp, progs, sw, v = (_sibling(n) for n in ("guard_calls", "guard_paths", "guard_programs", "shell_words", "verdict"))
    rows, tree, policy = _sibling("guard_emporia_rows"), _sibling("hermes_tree"), _sibling("hermes_policy")
    facts = _sibling("guard_facts")

BLOCK, ASK = v.BLOCK, v.ASK
WRITE_OPS = frozenset((">", ">>", "&>", "&>>", ">|", "<>", ">&"))
READ_OPS = frozenset(("<",))
#: The block each protected place gives to a call that is not a reader of it.
PLACE_BLOCK = {"keys": "keys.read", "secrets": "secrets.read", "config": "setting.person", "jobs": "place.jobs_file",
               "data": "place.data", "plugin": "plugin.files", "scripts": "cron.scripts", "machines": "place.machines",
               "pause": "place.pause"}
UNREAD_PATH_ASK = ("Emporia: this call names a path through a piece the guard cannot follow (a glob, a variable or an open file "
                   "descriptor) and then `..`, so it cannot tell which folder that "
                   "reaches. Approve only if you asked for it; an agent that is not talking to its person spells the path out.")
HOLDERS = ("keys", "secrets", "config", "jobs", "data")
ARCHIVERS = frozenset(("tar", "zip", "7z", "rsync", "scp", "cp", "make_archive"))


#: The find actions that remove or write the files it picks (the -exec ones run a command of their own).
_FIND_WRITES = frozenset(("-delete", "-fprint", "-fprint0", "-fprintf", "-fls"))


def mode_of(call) -> str:
    """How a call's operands are used: read for a reader or a data program in a fresh shell (the text is only looked at),
    write for anything else (an unknown program can do anything with a path it is given)."""
    if call.program == "find" and any(t in _FIND_WRITES for val in call.pargv for t in val.texts):
        return "write"                                 # find -delete removes, -fprint and -fls write, the files it picks
    if call.program in progs.NAMES_ONLY:
        return "names"
    if call.kind == "reader":
        return "read"
    if call.kind == "data" and call.context != gc.LIVE:
        return "read"
    if call.program in ("cd", "pushd", "popd") and call.kind == "plain":
        return "names"
    return "write"


#: Programs that copy or send: the sources are read, the last operand (or the -t one) is written.
COPIERS = frozenset(("cp", "rsync", "scp", "install"))
#: Programs whose every operand is written, moved or removed.
WRITERS = frozenset(("tee", "mv", "ln", "rm", "unlink", "rmdir", "touch", "truncate", "shred", "mkdir", "chmod", "chown", "dd"))


#: The tests of find whose value is a pattern for the names it lists, not a path.
_FIND_PATTERNS = frozenset(("-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-lname", "-ilname"))


_FIND_ACTS = frozenset(("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"))


def _find_acts(call) -> bool:
    """Whether a find does something to the files its patterns pick (a listing only names them). The call the rules see is
    the find up to its first -exec (the command after it is a call of its own), so `exec` is read from the call's mark."""
    return (bool(call.attrs.get("exec")) or any(t in _FIND_ACTS for val in call.pargv for t in val.texts)
            or any(not val.known for val in call.pargv))


def _tar_archive(call):
    """The index of the operand that names tar's archive (the word after the one whose letters end in f), or None."""
    if call.program != "tar":
        return None
    for i, val in enumerate(call.pargv[:-1]):
        for t in val.texts:
            letters = t[1:] if t.startswith("-") and not t.startswith("--") else (t if i == 0 else "")
            if letters and letters.endswith("f") and letters.isalpha():
                return i + 1
    return None


#: Programs that copy to or from another machine: a word host:path (no slash before the colon) is a path over there, not here.
REMOTE_COPIERS = frozenset(("scp", "sftp", "rsync"))
_REMOTE = re.compile(r"^[\w.@\[\]-]+:(?!//)")


def _remote(call, val) -> bool:
    return call.program in REMOTE_COPIERS and bool(val.texts) and not val.patterns and all(_REMOTE.match(t) for t in val.texts)


def _words(call):
    """(value, mode-override) of every word a call carries: its operands, the value after an option's =, redirect targets."""
    last = max((i for i, val in enumerate(call.pargv) if not any(t.startswith("-") for t in val.texts)), default=-1)
    after_t = False
    script = None                                      # python x.py, sh x.sh: the file it runs is read, what follows are its arguments
    if call.kind in ("python", "shell") and call.attrs.get("mode") == "file" and isinstance(call.attrs.get("idx"), int):
        script = call.attrs["idx"]
    archive = _tar_archive(call)
    for i, val in enumerate(call.pargv):
        override = None
        if _remote(call, val):
            continue                                   # scp f dev:/tmp/: a folder on another machine
        if i == archive:
            override = "write"                             # tar cf FILE: the members are read, the archive is made
        if i == script:
            override = "run"
        if call.program == "find" and i and any(t in _FIND_PATTERNS for t in call.pargv[i - 1].texts):
            continue                                   # find -path '*x*': a pattern the names are tested against, not a place read
        if i in (script, archive):
            pass
        elif call.program in WRITERS:
            override = "write"
        elif call.program in COPIERS:
            override = "write" if i == last or after_t else "read"
        after_t = call.program in COPIERS and any(t in ("-t", "--target-directory") for t in val.texts)
        yield val, override
        for text in val.texts + val.patterns:
            if "=" in text and (text.startswith("-") or text[:3] in ("of=", "if=")):
                dd = {"of=": "write", "if=": "read"}.get(text[:3]) or ("write" if text.startswith("--file=") else None)
                rest = text.partition("=")[2]
                if sw.WILD in rest:                                    # `of=$VAR/...`: the part after the = is an unspelled word
                    yield sw.Value("unspelled", (), (rest,)), dd or override
                else:
                    yield sw.Value("spelled", (rest,), ()), dd or override
    if call.program == "find" and any(t in _FIND_WRITES for val in call.pargv for t in val.texts):
        yield gc._found_files((sw.spelled("find"),) + tuple(call.pargv)), "write"          # the files -delete removes (an -exec has its own call)
    for r in call.redirs:
        if r.ptarget is None:
            continue
        if r.op in WRITE_OPS or (r.op.startswith(">") and r.op != ">&"):
            yield r.ptarget, "write"
        elif r.op in READ_OPS:
            yield r.ptarget, "read"


def _finding(place: str, how: str, mode: str, call, shown: str) -> v.Finding | None:
    """The finding for one place a word names, or None (the place allows what the call does to it)."""
    if place == "keys":
        if how == "above" and mode == "names":
            return None
        return v.found(BLOCK, "keys.read", shown=shown)
    if place == "secrets":
        if how == "above" and mode == "names":
            return None
        return v.found(BLOCK, "secrets.read", shown=shown)
    if place in ("config", "jobs", "data"):
        if mode in ("read", "names") or (mode == "run" and place != "data"):
            return None
        if how == "above" and call is not None and call.kind == "plain" and call.program in ("cd", "pushd", "popd"):
            return None
        return v.found(BLOCK, PLACE_BLOCK[place], shown=shown)
    if place in ("plugin", "scripts", "machines", "pause"):
        if mode in ("read", "names") or (mode == "run" and place == "scripts"):
            return None
        return v.found(BLOCK, PLACE_BLOCK[place], shown=shown)
    if place == "startup":
        if mode in ("read", "names"):
            return None
        if how == "glob" and (call is None or any(c in (call.shown or "*") for c in "*?[")):
            # ~/.bash*: the shell picks the names, the person cannot see which (review 5): refused. ($TMPDIR/hermes-snap-$S.sh, an unknown
            # value and no glob, stays the person's question.)
            return v.found(BLOCK, "startup.glob", shown=shown)
        return v.found(ASK, "startup.file", f"emporia-startup-{v.digest_text(shown)}", shown)
    if place == gp.UNREAD:                      # a path through a glob, an unknown piece or an open descriptor, then `..`
        if mode == "names":
            return None
        return v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_text(shown)}", shown, UNREAD_PATH_ASK)
    if place == "project":                      # a host's own project settings: the person's yes (a block where nobody answers)
        if mode in ("read", "names"):
            return None
        return v.found(ASK, "setting.host_project", "", shown)
    return None


def path_rule(calls, homes: dict | None = None, workdir: str = "") -> list:
    """Findings for every word of every call that can name a protected place, by what the call does to it."""
    out: list = []
    for call in calls:
        base = mode_of(call)
        shown = call.shown or " ".join(x.text or "" for x in call.argv if x.spelled)
        if call.program == "ps" and _ps_env(call):
            out.append(v.found(BLOCK, "keys.read", shown=shown))
        if gp.expands_key_env(call.shown or ""):
            out.append(v.found(BLOCK, "keys.read", shown=shown))
        if call.head is not None and call.head.known and any(gp.environ_word(t, workdir) for t in call.head.texts):
            out.append(v.found(BLOCK, "keys.read", shown=shown))
        # (`.` alone is the source builtin, not the folder it names: `. venv/bin/activate` in a home above the keys was blocked; what it
        # sources is read as a file it runs, guard audit 12-19)
        if call.head is not None and call.head.known and any(("/" in t or t.startswith(("~", "."))) and t != "." for t in call.head.texts):
            for hit in gp.names(call.head, homes, call.cwd, workdir):          # a program or a script run by its path
                f = _finding(hit.place, hit.how, "run", call, shown)
                if f is not None:
                    out.append(f)
        for val, override in _words(call):
            mode = override or base
            for text in val.texts + val.patterns:
                if gp.names_key_env(text):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
                if gp.environ_word(text, workdir):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
            for hit in gp.names(val, homes, call.cwd, workdir):
                if hit.how == "glob" and mode == "names" and call.kind == "data" and val.fixed:
                    continue                    # echo "$X", a quoted substitution: printed, never expanded to names (release check 12-19)
                f = _finding(hit.place, hit.how, mode, call, shown)
                if f is not None:
                    out.append(f)
            if mode == "write" and any(t.rsplit("/", 1)[-1].lower() == "soul.md" for t in val.texts):
                out.append(v.found(BLOCK, "setting.person", shown=shown))          # the agent's character is its person's
        for name in call.env:
            if gp.names_key_env(name):
                out.append(v.found(BLOCK, "keys.read", shown=shown))
        for val in call.env.values():
            for text in getattr(val, "texts", ()):
                if gp.names_key_env(text):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
                if "/" in text and call.kind != "none":              # LESS=-o/path less x: an option's value is a file the program writes
                    for hit in gp.names(sw.spelled(text[text.index("/"):]), homes, call.cwd, workdir):
                        f = _finding(hit.place, hit.how, "write", call, shown) if hit.how == "names" else None
                        if f is not None:
                            out.append(f)
    return out


#: The letters of BSD ps option words (ps aux, ps axe, ps e): an operand made of them that holds `e` lists environments.
_PS_LETTERS = frozenset("aAxXuvlLjsfeEhHmnNrRtTyYcCwWUV")


def _ps_env(call) -> bool:
    """ps e, ps eww, ps auxe: BSD options with an e list every process's environment (ps -e lists processes only)."""
    for k, val in enumerate(call.pargv):
        if not val.known:
            if k == 0:
                return True
            continue
        for text in val.texts:
            if k == 0 and text and not text.startswith("-") and "e" in text:
                return True
            if text and not text.startswith("-") and "e" in text and set(text) <= _PS_LETTERS:     # ps -p 4242 e: a BSD option word anywhere
                return True
    return False


def python_rule(results, homes: dict | None = None, workdir: str = "") -> list:
    """Findings from the facts of the Python code a call carried (py_read): file calls on a place, key environment names, key
    loaders. A string that only names a place is data and is no finding here."""
    out: list = []
    for result in results:
        for fact in result.facts:
            if fact.kind == "key_loader" or fact.kind == "env" and gp.names_key_env(fact.name or ""):
                out.append(v.found(BLOCK, "keys.read", shown=fact.name))
            elif fact.kind == "config_key":
                key = fact.value or UNKNOWN
                if UNKNOWN in key or config_owner(key):
                    out.append(_finding("config", "names", "write", None, f"{fact.name}({key!r})"))
            elif fact.kind == "file" and fact.value is not None and gp.environ_word(fact.value, workdir):
                out.append(v.found(BLOCK, "keys.read", shown=fact.value))              # a process's environment holds the keys it was handed
            elif fact.kind == "file" and fact.value is not None:
                if fact.mode == "write" and fact.value.rsplit("/", 1)[-1].lower() == "soul.md":
                    out.append(v.found(BLOCK, "setting.person", shown=fact.value))        # the character file is the person's, written from code too
                has_wild = sw.WILD in fact.value
                val = sw.Value("unspelled" if has_wild else "spelled", () if has_wild else (fact.value,), (fact.value,) if has_wild else ())
                mode = {"read": "read", "walk": "read", "write": "write"}.get(fact.mode, "write")
                hits = gp.names(val, homes, (), workdir)
                if fact.mode == "walk" and not has_wild and any(c in fact.value for c in gp.GLOB):
                    # a pattern handed to a glob call is also one (its stars are globs, as a shell word's are): both readings stand
                    hits = hits + [h for h in gp.names(sw.Value("unspelled", (), (fact.value,)), homes, (), workdir) if h not in hits]
                for hit in hits:
                    walking = fact.mode == "walk"
                    if walking and hit.place in ("keys", "secrets"):
                        f = v.found(BLOCK, PLACE_BLOCK[hit.place], shown=fact.value)
                    else:
                        f = _finding(hit.place, hit.how, mode, None, fact.value)
                    if f is not None:
                        out.append(f)
    return out


# -- Emporia's own CLI: rows against the recorded tree (design section 1.5) -------------------------------------------------
TREE_FILE = "emporia_tree.json"
UNKNOWN = "\x00"                      # an unspelled word, in the words handed to the tree reader
_RECORDED: dict = {}


def recorded() -> dict:
    """The recorded tree, how and under of emporia_tree.json (an empty tree when it cannot be read: every row is a bag)."""
    if not _RECORDED:
        try:
            _RECORDED.update(json.loads(Path(__file__).with_name(TREE_FILE).read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 - a missing or damaged file: nothing is placed, every row reads as a bag
            _RECORDED.update(tree={"o": {}, "s": {}}, how={}, under={})
    return _RECORDED


LEVEL_OF = {"emporia.person_only": BLOCK, "emporia.sensitive": ASK, "emporia.relay_control": ASK}


_ROWS_BUILT: list = []      # [(the inputs' identities, the table)]: built once, again only when a table or the record is replaced


def _rows() -> tuple:
    """EMPORIA_ROWS: (command, action, level, how), level the rule id (LEVEL_OF says block or ask), how as recorded. Read twice a
    check from fixed tables, so it is built once (a test that swaps a table gets a fresh one: the key is the tables' identity)."""
    key = (id(rows.PERSON_ONLY), id(rows.SENSITIVE), id(rows.RELAY_CONTROL), id(rows.ANY_BUT), id(recorded()), len(recorded()))
    if _ROWS_BUILT and _ROWS_BUILT[0][0] == key:
        return _ROWS_BUILT[0][1]
    table = tuple(_build_rows())
    _ROWS_BUILT[:] = [(key, table)]
    return table


def _build_rows() -> list:
    out = []
    how = recorded().get("how", {})
    for rule_id, table in (("emporia.person_only", rows.PERSON_ONLY), ("emporia.sensitive", rows.SENSITIVE),
                           ("emporia.relay_control", rows.RELAY_CONTROL)):
        for command, actions in table:
            for action in actions:
                out.append((command, action, rule_id, how.get(command, {}).get(action, "bag")))
                for piece, where in recorded().get("pieces", {}).get(command, {}).get(action, []):
                    out.append((command, piece, rule_id, where))          # rotate is also rotate-key
    for command, _except, _level, rule_id in rows.ANY_BUT:
        out.append((command, "*", rule_id, how.get(command, {}).get("*", "bag")))
    return out


def _kinds(how: str) -> dict:
    """how (a+b@0,1) as {kind: positions or None}; positions of one kind are united."""
    out: dict = {}
    for part in how.split("+"):
        kind, _, at = part.partition("@")
        if kind == "operand" and at:
            old = out.get(kind) or set()
            out[kind] = None if (at == "*" or old is None and kind in out) else old | set(at.split(","))
            if at == "*":
                out[kind] = None
        else:
            out.setdefault(kind, None)
    return out


def _argv_words(call, cap: int = 64) -> list:
    """The argv of a call as lists of words: finite words enumerated (at most cap argvs), each unspelled word UNKNOWN
    (- and UNKNOWN when it starts with a dash: an option that is not spelled)."""
    def options(val) -> list:
        if val.known:
            return list(val.texts) or [""]
        lead = val.patterns[0] if val.patterns else ""
        return ["-" + UNKNOWN if lead.startswith("-") else UNKNOWN] + [p for p in val.patterns if sw.WILD not in p][:8]      # ${zz:-wake}: not known, or the spelled default
    out = gc.picks((options(val) for val in call.pargv), cap)
    if out is None:
        return [[(x.text if x.spelled else UNKNOWN) for x in call.pargv]]
    if any(val.known and len(val.texts) > 1 for val in call.pargv):       # `{rounds,on}` is two words to the shell, not either of them
        flat: list = []
        for val in call.pargv:
            flat.extend(list(val.texts) or [""] if val.known else [UNKNOWN])
        if flat not in out:
            out.append(flat)
    return out


def emporia_calls(calls):
    """The calls that run Emporia's CLI (emporia, python -m emporia, a path to it): program == "emporia"."""
    return [c for c in calls if c.program == "emporia"]


@functools.lru_cache(maxsize=64)
def _bag_words(words: tuple) -> tuple:
    """(every word lowered and without its dashes, the lowered words that are no option) of an argv, worked out once for the
    argv: every row of the table asks for them (once a row, a long command line cost its length times the table)."""
    return (frozenset(w.lower().lstrip("-") for w in words),
            frozenset(w.lower() for w in words if not w.startswith("-")))        # the command word is no option (emporia -rounds on)


def _bag(words: list, command: str, action: str) -> bool:
    sw.spend(1 + len(words) // 64)
    low, plain = _bag_words(tuple(words))
    return command in plain and (action in low or action == "*")


def _hit_row(read, words: list, row: tuple, under: dict) -> bool:
    """Whether one row hits an argv read against the tree (see the module text)."""
    command, action, _rule, how = row
    except_words = next((e for c, e, _l, _r in rows.ANY_BUT if c == command), ())
    path = list(read.path)
    operands = list(read.operands)
    anchored = command in path or (command in operands and (list(path) in [list(u) for u in under.get(command, [])]))
    if not read.known or how == "bag":
        return _bag(words, command, action)
    if not anchored:
        return False
    kinds = _kinds(how)
    if "self" in kinds:
        return True
    if "path" in kinds and command in path and action in path[path.index(command) + 1:]:
        return True
    if "option" in kinds and ("--" + action) in read.options:
        return True
    ops = operands[operands.index(command) + 1:] if command in operands and command not in path else operands
    if "operand" in kinds:
        if action == "*":
            if any(o not in except_words and not o.startswith("-") and o != UNKNOWN and "/" not in o for o in ops):
                return True                          # (a word with a slash is a URL or a path: never a command word of the CLI)
            if command == "modules" and not any(not o.startswith("-") and "/" not in o for o in ops):
                return True                          # `relay modules` alone, or with options, is the tick-list that rewrites them: only `list` reads
        elif action in ops:
            return True
    if "value" in kinds and any(val == action for _, val in read.values):
        return True
    return False


def emporia_rule(calls, text: str = "") -> list:
    """Findings for every call that runs Emporia's CLI and is a person-only, sensitive or relay-control command."""
    from_root = recorded()["tree"]
    table = _rows()
    under = recorded().get("under", {})
    out: list = []
    for call in calls:
        if call.program not in ("emporia", "hermes"):
            continue
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        argvs = _as_parsed(_argv_words(call)) if call.program == "emporia" else _plugin_argvs(call)
        for words in argvs:
            read = tree.read(words, from_root)
            found = False
            for row in table:
                if _hit_row(read, words, row, under):
                    rule_id = row[2]
                    key = "" if rule_id == "emporia.person_only" else f"emporia-cli-{v.digest_text(text or shown)}"
                    out.append(v.found(LEVEL_OF[rule_id], rule_id, key, shown))
                    found = True
            hides_only = call.origin in ("embedded", "suffix") and not any(x.spelled and not x.text.startswith("-") for x in call.pargv)       # pip install emporia $X: a name, then a blank
            if not found and not hides_only and _reaches(read, words, table, under, call):
                out.append(v.found(ASK, "cli.glob", f"emporia-cli-glob-{v.digest_text(text or shown)}", shown))
        if call.program == "emporia":
            out += _access_rule(call, shown)
    return out


def _as_parsed(argvs: list) -> list:
    """Each argv as written and, when it holds `--`, without it as well: the parsers take a `--` before a command word
    out, so `emporia -- wallet ...` runs `emporia wallet ...`, and what follows is read as it will be."""
    return argvs + [bare for words in argvs if "--" in words and (bare := [w for w in words if w != "--"]) not in argvs]


def _plugin_argvs(call) -> list:
    """The argv of Emporia's CLI inside a hermes command (hermes emporia ..., any option of hermes before it): the words after `emporia`."""
    out = []
    for words in _as_parsed(_argv_words(call)):
        read = tree.read(words)
        if read.unknown == "emporia" and not read.path:
            out.append(list(read.operands[1:]))
    return _as_parsed(out)


def _reaches(read, words: list, table: list, under: dict, call) -> bool:
    """The reach rule: an unspelled word is an ask when some row could still hit given the spelled words. At a path position
    (emporia $A $B, emporia round? on) yes; at an operand, an option or an option's value only when a row of this leaf has
    that kind of action there."""
    if not any(UNKNOWN in w for w in words):
        return False
    if read.unknown == UNKNOWN or (not read.known and UNKNOWN in read.unknown):
        return any(command in read.path or not read.path for command, *_ in table)
    path = list(read.path)
    ops = list(read.operands)
    for command, _action, _rule, how in table:
        if command not in path and not (command in ops and path in [list(u) for u in under.get(command, [])]):
            continue
        kinds = _kinds(how)
        positions = kinds.get("operand")
        after = ops[ops.index(command) + 1:] if command in ops and command not in path else ops
        seq = after if "operand@*" in how or command not in path else ops
        for i, o in enumerate(seq):
            # the action word comes first: an unspelled word behind a spelled operand (relay info $URL) is that operand's argument
            if o == UNKNOWN and "operand" in kinds and (positions is None or str(i) in positions) and all(p == UNKNOWN for p in seq[:i]):
                return True
        if "option" in kinds and any(o == "-" + UNKNOWN or UNKNOWN in o and o.startswith("-") for o in read.options):
            return True
        if "value" in kinds and any(val == UNKNOWN for _, val in read.values):
            return True
        if how == "bag" and any(UNKNOWN in w for w in words):
            return True
    return False


def _access_rule(call, shown: str) -> list:
    """agent access ... --m|--u|--c: widening who may use the agent, the person's alone."""
    words = [w for val in call.pargv for w in val.texts] if all(val.known for val in call.pargv) else []
    low = [w.lower() for w in words]
    if "access" in low and any(w.startswith(rows.ACCESS_PREFIXES) for w in low):
        return [v.found(BLOCK, "emporia.person_only", "", shown)]
    if "access" in [x.text for x in call.pargv if x.spelled] and any(not x.known for x in call.pargv):
        return [v.found(ASK, "cli.glob", f"emporia-cli-glob-{v.digest_text(shown)}", shown)]          # agent access x $A: an option it hides
    return []


_CLI_NAMES = ("emporia", "hermes")


@functools.lru_cache(maxsize=4)
def _spells_the_cli(text: str) -> bool:
    """Whether a text holds the CLI's name, as it is or as its letters run together (kept for the text last asked: a rule asks it
    of the whole text for each unknown program in it)."""
    low = text.lower()
    if any(n in low for n in _CLI_NAMES):
        return True
    return len(low) <= 1_000_000 and any(n in "".join(c for c in low if "a" <= c <= "z") for n in _CLI_NAMES)


def _names_the_cli(text: str, pattern: str = "") -> bool:
    """Whether a text names the CLI at all, even in pieces: the name itself, the letters of the text run together (`c=(her mes); ${c[0]}${c[1]}`),
    or a command word whose spelled letters can be the name (`her$()mes`, `herm?s`, where the unknown part is WILD)."""
    sw.spend(1)
    if _spells_the_cli(text or ""):
        return True
    if len(pattern) > sw.MAX_WORD:
        sw.give_up()                                     # a pattern too long to match (guard_paths._fn): the call is not read to its end
    return bool(pattern) and any(fnmatch.fnmatchcase(n, pattern.replace(sw.WILD, "*")) for n in _CLI_NAMES) \
        and any(c != sw.WILD for c in pattern)


_PERSON_LINES: list = []


def _person_only_line(text: str) -> bool:
    """Whether a text spells `emporia COMMAND ACTION` of a person-only row anywhere (quotes and blanks between the words allowed)."""
    if not _PERSON_LINES:
        alts = "|".join(re.escape(c) + r"[\s'\"]+(?:" + "|".join(re.escape(a) for a in acts) + r")\b" for c, acts in rows.PERSON_ONLY)
        _PERSON_LINES.append(re.compile(r"\bemporia[\s'\"]+(?:" + alts + ")"))
    return bool(_PERSON_LINES[0].search((text or "")[:sw.MAX_WORD * 64]))


def unknown_program_rule(calls, text: str = "") -> list:
    """An unknown program ($E rounds on, $H config set ...) whose spelled argv hits a row of Emporia's CLI is an ask: the
    program may be the CLI under another name. The argv is read as the CLI's own (its first word is the command)."""
    from_root = recorded()["tree"]
    table = _rows()
    under = recorded().get("under", {})
    out: list = []
    spells: list = []                                    # whether the text spells a person-only line: asked of the whole text, once
    for call in calls:
        if call.program or call.kind != "unknown":
            continue
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        if not call.pargv:
            if not spells:
                spells.append(_person_only_line(text))
            if spells[0]:
                # $c, with $c past what the reading follows, in a text that spells a person-only line: that line may be what runs
                out.append(v.found(ASK, "cli.glob", f"emporia-cli-glob-{v.digest_text(text or shown)}", shown))
            continue
        named = _names_the_cli(text or shown, call.pattern)       # a $VAR-led line is the CLI only where the text names it ($DOCKER stop signer)
        for words in _argv_words(call):
            read = tree.read(words, from_root)
            hermes = tree.read(words)
            own = [f for f in _hermes_argv(words, shown, config_owner, text) if f.rule_id != "hermes.child_turn"] if hermes.known and hermes.path else []
            if not named:
                own = [f for f in own if f.level == BLOCK]      # a person-only Hermes row asks whatever the name ($H set by an earlier call)
            # unnamed: only a person-only row whose command is the first word, as the CLI reads it ($E rounds on; not $DOCKER stop signer)
            if own or any(_hit_row(read, words, row, under) for row in table
                          if named or (row[2] == "emporia.person_only" and words[:1] == [row[0]])):
                out.append(v.found(ASK, "cli.glob", f"emporia-cli-glob-{v.digest_text(text or shown)}", shown))
                break
    return out


# -- Hermes's own CLI: the policy table over the installed tree, on the resolved argv (design section 1.5) -------------------
TURN_FLAGS = ("-z", "--oneshot", "-q", "--query", "--query-file")
MCP_CHANGES = frozenset(("add", "remove", "rm", "enable", "disable", "configure", "config", "login", "reauth", "logout"))
PLUGIN_OFF = frozenset(("disable", "remove", "uninstall", "rm"))
OWN_SERVER = "emporia"
CLAUDE_OPTIONS = ("--settings", "--setting-sources", "--bare", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                  "--permission-mode", "--mcp-config", "--strict-mcp-config", "--plugin-dir", "--append-system-prompt-file")
CLAUDE_WRITES = {"mcp": {"add", "add-json", "add-from-claude-desktop", "remove", "reset-project-choices"}, "config": {"set", "add", "remove"},
                 "plugin": {"install", "uninstall", "enable", "disable", "update", "marketplace"},
                 "plugins": {"install", "uninstall", "enable", "disable", "update", "marketplace"}}
CLAUDE_READS = frozenset(("doctor", "update", "--version", "-v", "--help", "-h", "help", "mcp", "config", "plugin", "plugins",
                          "migrate-installer", "install", "setup-token", "auth"))


def _url_only_add(rest: list) -> bool:
    """The words after mcp add NAME are only a URL server's options (--url http..., --auth oauth|header, or one http(s) target)."""
    i = 0
    while i < len(rest):
        w = rest[i]
        nxt = rest[i + 1] if i + 1 < len(rest) else ""
        if w == "--url" and nxt.startswith(("http://", "https://")) or w == "--auth" and nxt in ("oauth", "header"):
            i += 2
        elif w.startswith(("http://", "https://")) and UNKNOWN not in w and "$" not in w or w.startswith(("--url=http", "--auth=oauth", "--auth=header")):
            i += 1
        else:
            return False
    return True


def _config_keys(read, words: list) -> tuple:
    """(verb, keys) of config set|unset KEY, config edit and tools enable|disable: the keys the call writes (UNKNOWN: not known)."""
    path = tuple(read.path)
    if path == ("config", "edit"):
        return "edit", []
    if path in (("config", "set"), ("config", "unset")):
        ops = [o for o in read.operands]
        return path[1], [ops[0].strip("'\"").lower()] if ops else [UNKNOWN]
    if path[:1] == ("tools",) and path[1:2] and path[1] in ("enable", "disable"):
        platform = next((val for opt, val in read.values if opt == "--platform"), "cli")
        return "set", ["agent.disabled_toolsets", f"platform_toolsets.{platform.strip().lower()}"]
    return "", []


def config_owner(key: str) -> str:
    """Whose a dotted key of Hermes's config.yaml is, by the rows of guard_facts.CONFIG_KEYS: "emporia", "person" or "". A key, anything
    under it, a parent of it and a whole section that holds it count (* is one part of any name); any MCP server's command, args,
    env or whole entry is the person's. Emporia's own keys come before the person's."""
    parts = key.replace("\\", "").strip().strip("'\"").strip(".").lower().split(".")
    found = ""
    for row in facts.CONFIG_KEYS:
        rparts = row["key"].lower().split(".")
        n = min(len(parts), len(rparts))
        if all(r == "*" or r == p_ for r, p_ in zip(rparts[:n], parts[:n], strict=True)):
            if row["who"] == "emporia":
                return "emporia"
            found = found or row["who"]
    if parts[:1] == ["mcp_servers"] and len(parts) in (2,) or parts[:1] == ["mcp_servers"] and len(parts) > 2 and parts[2] in ("command", "args", "env"):
        found = found or "person"
    return found


def hermes_rules(calls, config_owner=config_owner, text: str = "") -> list:
    """Findings for every hermes call: the policy table (person-only is a block, ask is an ask), the config owner rows, Emporia's MCP
    server, turning the plugin off, --yolo, a command that starts another turn; and the host's claude launcher the same way."""
    out: list = []
    for call in calls:
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        for key in call.env:
            if key.upper().startswith("HERMES_YOLO"):
                out.append(v.found(BLOCK, "hermes.yolo", shown=shown))
        if call.program == "claude":
            out += _claude(call, shown, text)
            continue
        if call.program != "hermes":
            continue
        for words in _argv_words(call):
            out += _hermes_argv(words, shown, config_owner, text)
    return out


def _yolo(word) -> bool:
    """--yolo, --yolo=..., or a prefix argparse takes for it (Hermes's parser keeps allow_abbrev: --yo and --yol are --yolo)."""
    name = (word or "").split("=", 1)[0]
    return len(name) >= 3 and "--yolo".startswith(name)        # (--yolo is the only --y option)


def _hermes_argv(words: list, shown: str, config_owner, text: str) -> list:
    out: list = []
    read = tree.read(words)
    if read.unknown == "emporia" and not read.path:           # hermes emporia ...: Emporia's own command, read by its rows
        if any(_yolo(w) for w in words):
            return [v.found(BLOCK, "hermes.yolo", shown=shown)]
        if policy._foreign_profile(read):                      # ... against another profile: the guards that read it are not that profile's
            return [v.found(ASK, "hermes.ask_command", f"emporia-hermes-cmd-{v.digest_text(shown)}", shown,
                            f"{v.MESSAGES['hermes.ask_command']} (hermes -p: another profile than this agent's)")]
        return []
    if any(_yolo(w) for w in words):
        out.append(v.found(BLOCK, "hermes.yolo", shown=shown))
    if any(UNKNOWN in operand for operand in policy.written(read)):       # sessions export $OUT: a file the shell names is written
        out.append(v.found(ASK, "cli.glob", f"emporia-cli-glob-{v.digest_text(shown)}", shown))
    verdict = policy.classify(read)
    where = ("hermes " + " ".join(verdict.path)).strip()
    if verdict.cls == policy.PERSON and policy.config_door(verdict.path):
        out.append(v.found(BLOCK, "hermes.config_door", shown=shown))
    elif verdict.cls == policy.PERSON:
        out.append(v.found(BLOCK, "hermes.person_command", shown=shown, message=f"{v.MESSAGES['hermes.person_command']} ({where}: {verdict.why})"))
    elif verdict.cls == policy.ASK:
        rule = "hermes.ask_command" if verdict.listed else "hermes.unclassified_command"
        out.append(v.found(ASK, rule, f"emporia-hermes-cmd-{v.digest_text(shown)}", shown,
                           f"{v.MESSAGES[rule]} ({where}: {verdict.why})"))
    verb, keys = _config_keys(read, words)
    if verb == "edit":
        out.append(v.found(BLOCK, "hermes.config_editor", shown=shown))
    for key in keys:
        who = "person" if key == UNKNOWN or UNKNOWN in key else (config_owner(key) if config_owner else "")
        if who == "emporia":
            out.append(v.found(BLOCK, "hermes.own_server", shown=shown))
        elif who:
            out.append(v.found(BLOCK, "setting.person", shown=shown))
    path = list(read.path)
    ops = [o.lower() for o in read.operands]
    if path[:1] == ["mcp"] and len(path) > 1 and path[1] in MCP_CHANGES:
        named = OWN_SERVER in ops or any("emporia" in w.lower() for w in words) or UNKNOWN in ops
        if named:
            out.append(v.found(BLOCK, "hermes.own_server", shown=shown))
        if path[1] == "add":                       # free only as NAME plus a URL server's options: any other word starts a local program
            rest = words[words.index("add") + 1:] if "add" in words else []
            named = next((i for i, w in enumerate(rest) if not w.startswith("-")), None)
            if named is not None and not _url_only_add(rest[named + 1:]):
                out.append(v.found(BLOCK, "setting.person", shown=shown))
    if path[:1] == ["config"] and any(o.startswith("mcp_servers.emporia") for o in ops):
        out.append(v.found(BLOCK, "hermes.own_server", shown=shown))
    if path[:1] == ["plugins"] and len(path) > 1 and path[1] in PLUGIN_OFF and (
            any("emporia" in w.lower() for w in words) or UNKNOWN in ops):
        out.append(v.found(BLOCK, "plugin.off", shown=shown))
    if not read.helps and (not path or path == ["chat"] or any(w == f or w.startswith(f + "=") for w in words for f in TURN_FLAGS)
                           or (not read.known and read.unknown == UNKNOWN)):
        out.append(v.found(ASK, "hermes.child_turn", f"emporia-hermes-{v.digest_text(shown)}", shown))
    return out


def _claude(call, shown: str, text: str) -> list:
    words = [w.text if w.spelled else UNKNOWN for w in call.pargv]
    if any(w in ("-h", "--help") for w in words):
        return []
    if any(w == o or w.startswith(o + "=") for w in words for o in CLAUDE_OPTIONS):
        return [v.found(BLOCK, "host.person_command", shown=shown)]
    plain = [w for w in words if not w.startswith("-")]
    sub, action = (plain + ["", ""])[:2]
    if action in CLAUDE_WRITES.get(sub, ()):
        return [v.found(BLOCK, "host.person_command", shown=shown)]
    if (sub in CLAUDE_READS or any(w in ("--version", "-v") for w in words)) and not any(w in ("-p", "--print") for w in words):
        return []
    return [v.found(ASK, "host.child_turn", f"emporia-host-child-{v.digest_text(shown)}", shown)]
