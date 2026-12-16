"""The rule functions of the key guard (design section 2): each takes what the resolver read and returns Findings. A rule never
returns an answer and never sees another rule's findings; `verdict.combine` is the only place an answer is made.

Step 4 holds the path rule (keys, secrets, the places of `guard_facts.PLACES`, the plugin's files, the scheduled-job scripts,
startup files, `/proc/*/environ`, `ps e`, key environment names, key loaders). The CLI rows, the setting rule, the internals and
the runtime rows are added to this file in the steps that follow.

Self-contained (the sibling modules only).
"""

from __future__ import annotations

try:
    from . import guard_calls as gc
    from . import guard_paths as gp
    from . import guard_programs as progs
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

BLOCK, ASK = v.BLOCK, v.ASK
WRITE_OPS = frozenset((">", ">>", "&>", "&>>", ">|", "<>", ">&"))
READ_OPS = frozenset(("<",))
#: The block each protected place gives to a call that is not a reader of it.
PLACE_BLOCK = {"keys": "keys.read", "secrets": "secrets.read", "config": "setting.person", "jobs": "place.jobs_file",
               "data": "place.data", "plugin": "plugin.files", "scripts": "cron.scripts"}
HOLDERS = ("keys", "secrets", "config", "jobs", "data")
ARCHIVERS = frozenset(("tar", "zip", "7z", "rsync", "scp", "cp", "make_archive"))


def mode_of(call) -> str:
    """How a call's operands are used: `read` for a reader or a data program in a fresh shell (the text is only looked at),
    `write` for anything else (an unknown program can do anything with a path it is given)."""
    if call.program in progs.NAMES_ONLY:
        return "names"
    if call.kind == "reader":
        return "read"
    if call.kind == "data" and call.context != gc.LIVE:
        return "read"
    if call.program in ("cd", "pushd", "popd") and call.kind == "plain":
        return "names"
    return "write"


#: Programs that copy or send: the sources are read, the last operand (or the `-t` one) is written.
COPIERS = frozenset(("cp", "rsync", "scp", "install"))
#: Programs whose every operand is written, moved or removed.
WRITERS = frozenset(("tee", "mv", "ln", "rm", "unlink", "rmdir", "touch", "truncate", "shred", "mkdir", "chmod", "chown", "dd"))


def _words(call):
    """(value, mode-override) of every word a call carries: its operands, the value after an option's `=`, redirect targets."""
    last = max((i for i, val in enumerate(call.pargv) if not any(t.startswith("-") for t in val.texts)), default=-1)
    after_t = False
    for i, val in enumerate(call.pargv):
        override = None
        if call.program in WRITERS:
            override = "write"
        elif call.program in COPIERS:
            override = "write" if i == last or after_t else "read"
        after_t = call.program in COPIERS and any(t in ("-t", "--target-directory") for t in val.texts)
        yield val, override
        for text in val.texts:
            if "=" in text and (text.startswith("-") or text[:3] in ("of=", "if=")):
                dd = {"of=": "write", "if=": "read"}.get(text[:3])
                yield sw.Value("spelled", (text.partition("=")[2],), ()), dd or override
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
        if mode in ("read", "names"):
            return None
        if how == "above" and call is not None and call.kind == "plain" and call.program in ("cd", "pushd", "popd"):
            return None
        return v.found(BLOCK, PLACE_BLOCK[place], shown=shown)
    if place in ("plugin", "scripts"):
        if mode in ("read", "names"):
            return None
        return v.found(BLOCK, PLACE_BLOCK[place], shown=shown)
    if place == "startup":
        if mode in ("read", "names"):
            return None
        return v.found(ASK, "startup.file", f"emporia-startup-{v.digest_text(shown)}", shown)
    return None


def path_rule(calls, homes: dict | None = None, workdir: str = "") -> list:
    """Findings for every word of every call that can name a protected place, by what the call does to it."""
    out: list = []
    for call in calls:
        base = mode_of(call)
        shown = call.shown or " ".join(x.text or "" for x in call.argv if x.spelled)
        if call.program == "ps" and _ps_env(call):
            out.append(v.found(BLOCK, "keys.read", shown=shown))
        for val, override in _words(call):
            mode = override or base
            for text in val.texts + val.patterns:
                if gp.names_key_env(text):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
                if text.startswith("/proc/") and gp.proc_environ(gp.components(text)):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
            for hit in gp.names(val, homes, call.cwd, workdir):
                f = _finding(hit.place, hit.how, mode, call, shown)
                if f is not None:
                    out.append(f)
        for name in call.env:
            if gp.names_key_env(name):
                out.append(v.found(BLOCK, "keys.read", shown=shown))
        for val in call.env.values():
            for text in getattr(val, "texts", ()):
                if gp.names_key_env(text):
                    out.append(v.found(BLOCK, "keys.read", shown=shown))
    return out


def _ps_env(call) -> bool:
    """`ps e`, `ps eww`, `ps auxe`: BSD options with an `e` list every process's environment (`ps -e` lists processes only)."""
    for val in call.pargv[:1]:
        if not val.known:
            return True
        for text in val.texts:
            if text and not text.startswith("-") and "e" in text:
                return True
    return False


def python_rule(results, homes: dict | None = None, workdir: str = "") -> list:
    """Findings from the facts of the Python code a call carried (`py_read`): file calls on a place, key environment names, key
    loaders. A string that only names a place is data and is no finding here."""
    out: list = []
    for result in results:
        for fact in result.facts:
            if fact.kind == "key_loader" or fact.kind == "env" and gp.names_key_env(fact.name or ""):
                out.append(v.found(BLOCK, "keys.read", shown=fact.name))
            elif fact.kind == "file" and fact.value is not None:
                has_wild = sw.WILD in fact.value
                val = sw.Value("unspelled" if has_wild else "spelled", () if has_wild else (fact.value,), (fact.value,) if has_wild else ())
                mode = {"read": "read", "walk": "read", "write": "write"}.get(fact.mode, "write")
                for hit in gp.names(val, homes, (), workdir):
                    walking = fact.mode == "walk"
                    if walking and hit.place in ("keys", "secrets"):
                        f = v.found(BLOCK, PLACE_BLOCK[hit.place], shown=fact.value)
                    else:
                        f = _finding(hit.place, hit.how, mode, None, fact.value)
                    if f is not None:
                        out.append(f)
    return out
