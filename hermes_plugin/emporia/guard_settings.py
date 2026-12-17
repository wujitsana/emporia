"""The rules of the key guard that read what a call sets or starts (design section 2.3, step 6): the setting rule, the internals rows, the
runtime rows, relay-open, dispatch and the job rows. Each takes the calls (and the Python results) the resolver read and returns
verdict.Findings; none returns an answer.

* setting_rule: a setting of key_guard_names (the person's, the mainnet switch, the wake modes, the limits, Hermes's own
  switches, the relay's) assigned in a call's env, an export, a Python environment write, a hermes config set, or a line a call
  writes into an env-kind or config file. A pure read is no finding: a read is no assignment in the tree.
* internals_rule: the functions behind the person's acts, called from Python (by their resolved dotted name).
* runtime_rule: Emporia's runtime loaded or started inside a turn (an import, -m emporia.X, emporia-mcp, a package script).
* relay_rule: opening a relay to other machines (relay_server --host, docker or systemctl over the relay's name, the relay's
  folder as a word).
* dispatch_rule: Hermes's tool registry called from code.
* jobs_rule, jobs_tool_rule: a scheduled job made or changed (hermes cron ..., the job tool).

Self-contained (the sibling modules only). Names a scan reads are built from parts.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

try:
    from . import _common
    from . import guard_paths as gp
    from . import profile_paths
    from . import job_call as jobs
    from . import key_guard_names as names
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
    gp, jobs, names, sw, v = (_sibling(n) for n in ("guard_paths", "job_call", "key_guard_names", "shell_words", "verdict"))
    _common, profile_paths = _sibling("_common"), _sibling("profile_paths")

BLOCK, ASK = v.BLOCK, v.ASK
WILD = "\x00"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
CONFIG_FILES = (".env", "config.yaml", "config.yml")
EXPORTERS = frozenset(("export", "declare", "typeset", "local", "readonly"))
#: Builtins that make a shell variable by its bare name (read NAME, unset NAME, mapfile NAME); printf -v NAME is read apart.
NAME_MAKERS = frozenset(("unset", "read", "readarray", "mapfile", "getopts"))
#: Programs that hand NAME=value words to a child as its environment (besides the wrappers, whose kind says so).
ENV_TAKERS = frozenset(("make", "gmake", "docker", "podman", "nerdctl", "tmux", "screen", "cross-env", "dotenv", "flock", "uv", "pipenv",
                        "poetry", "npx", "pnpm", "yarn", "bunx", "runuser", "chroot", "nohup", "setsid", "timeout", "nice", "ionice", "stdbuf"))
ENV_FILE_OPTS = ("--env-file", "--envfile", "--dotenv")
_EXPANSION_SET = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?=")
#: The relay's own settings: opening it to other machines, who may use it, where its agent may go, what it does with visitors.
RELAY_OPEN_NAMES = frozenset(("EMPORIA_RELAY_ACCESS", "EMPORIA_RELAY_MEMBERS", "EMPORIA_VISIT_POLICY", "EMPORIA_VISIT_RELAYS",
                              "EMPORIA_VISIT_DENY", "EMPORIA_HOME", "EMPORIA_VISITORS", "EMPORIA_BACKUP_RELAYS"))


class _Names:
    """The setting names of key_guard_names, compiled once (a name is matched whole: never a regex over a text)."""

    def __init__(self) -> None:
        self.mainnet = frozenset(names.MAINNET_SETTING)
        self.limits = [re.compile(p) for p in names.LIMIT_SETTINGS]
        self.person = [re.compile(p) for p in names.PERSON_SETTINGS]
        self.generic = re.compile(names.ANY_SETTING)
        self.switches = [re.compile(p, re.I) for p in names.HERMES_SWITCHES]


_NAMES: list = []


def _compiled() -> _Names:
    if not _NAMES:
        _NAMES.append(_Names())
    return _NAMES[0]


# -- places ---------------------------------------------------------------------------------------------------------------
#: The variables that say where a profile's files are read from. Set for a command, exported (Hermes carries an export into
#: later calls) or written as a setting, each is the person's, unless it keeps the place where it already points, or
#: HERMES_HOME names a throwaway test home (rel-inl2: another agent's profile is neither).
PLACE_VARS = ("EMPORIA_KEYS_DIR", "EMPORIA_DOTENV", "HERMES_HOME")
_PROFILE_MARKS = (("auth.json",), (".env",), ("home", ".hermes", "keys"), ("keys",), ("plugin-data", "emporia", "made-by-setup"),
                  ("plugin-data", "emporia", "emporia.json"))


def _active_home() -> str:
    try:
        return str(_common.home())
    except Exception:  # noqa: BLE001 - no active home: nothing is "the same place"
        return os.environ.get("HERMES_HOME", "")


def _inside(path: Path, other: Path) -> bool:
    return path == other or other in path.parents


def place_kept(name: str, value: str) -> bool:
    """Whether NAME=value leaves the place where it already points (the variable itself, or the same path)."""
    if value in (f"${name}", f"${{{name}}}"):
        return True
    current = _active_home() if name == "HERMES_HOME" else os.environ.get(name, "")
    if not current or not value or "$" in value or "\x60" in value or WILD in value:
        return False
    try:
        return os.path.realpath(os.path.expanduser(value)) == os.path.realpath(current)
    except (OSError, ValueError):
        return False


def test_home(value: str) -> bool:
    """Whether HERMES_HOME=value is a throwaway folder and no one's profile: an absolute path (or ~), read through its links,
    that is not the active home, the Hermes root, or inside or around them (no other agent's profiles/NAME), and holds no
    profile's secrets or keys nor a profiles folder with a config. A path that cannot be resolved ($VAR, a glob) is not one."""
    if not value or any(c in value for c in "$*?[{\n\x60") or WILD in value:
        return False
    value = os.path.expanduser(value)
    if not os.path.isabs(value):
        return False
    try:
        path = Path(os.path.realpath(value))
        if path == Path(path.anchor):
            return False
        home = _active_home()
        if home:
            real = Path(os.path.realpath(home))
            for known in (real, Path(os.path.realpath(profile_paths.of(real).root))):
                if _inside(path, known) or _inside(known, path):
                    return False
        if any(path.joinpath(*parts).exists() for parts in _PROFILE_MARKS):
            return False
        profiles = path / "profiles"
        if profiles.is_dir() and any(p.joinpath("config.yaml").exists() for p in profiles.iterdir()):
            return False
        return not profile_paths.of(path).is_agent()
    except (OSError, ValueError, RuntimeError):
        return False


def _place(name: str, value: str | None) -> tuple[str, str] | None:
    if value is None or place_kept(name, value) or (name == "HERMES_HOME" and test_home(value.strip("'\""))):
        return None                     # (a bare export NAME re-exports the place it has)
    return BLOCK, "setting.person"


def classify(name: str, value: str | None = None, generic: bool = True) -> tuple[str, str] | None:
    """(level, rule id) of assigning name, or None. value is the text assigned (None: not known). generic: whether any other
    EMPORIA_ name counts (it does in a file and for the CLI itself; handed to another program it is a test run, not a setting)."""
    n = _compiled()
    up = name.strip().strip("'\"")
    if up in PLACE_VARS:
        return _place(up, value)
    if up in n.mainnet:
        return BLOCK, "emporia.person_only"
    if up == "EMPORIA_RELAY_TURN_TOOLS":
        return BLOCK, "setting.turn_tools"
    if up in ("EMPORIA_WAKE", "EMPORIA_ALLOWED_USERS"):
        return BLOCK, "setting.wake"
    if up == "EMPORIA_RELAY_HOST":
        if value is not None and value.strip("'\"").startswith(LOCAL_HOSTS):
            return (BLOCK, "setting.person") if generic else None       # in front of the CLI itself it is the person's setting like any other
        return BLOCK, "relay.open"
    if up in RELAY_OPEN_NAMES:
        return BLOCK, "relay.open"
    if up == "EMPORIA_RELAY_URL":
        return BLOCK, "relay.home"
    if any(p.fullmatch(up) for p in n.limits):
        return ASK, "emporia.sensitive"
    if any(p.fullmatch(up) for p in n.person) or any(p.fullmatch(up) for p in n.switches):
        return BLOCK, "setting.person"
    if generic and n.generic.fullmatch(up):
        return BLOCK, "setting.person"
    return None


def _finding(level: str, rule_id: str, shown: str, text: str):
    key = f"emporia-setting-{v.digest_text(text or shown)}" if level == ASK else ""
    return v.found(level, rule_id, key, shown)


def assignments(text: str) -> list[tuple[str, str]]:
    """(NAME, value) of each NAME=value and NAME: value (also quoted: "NAME": "value") in a text; a token at a time."""
    out: list = []
    cleaned = text
    for ch in "\"'{},;()[]\n\t#|":
        cleaned = cleaned.replace(ch, " ")
    tokens = cleaned.replace(" :", ":").split(" ")
    for i, tok in enumerate(tokens):
        if not tok:
            continue
        for sep in ("=", ":"):
            head, found, tail = tok.partition(sep)
            if found and head and all(c.isalnum() or c == "_" for c in head) and head[0].isalpha():
                if not tail and sep == ":":
                    tail = next((t for t in tokens[i + 1:i + 3] if t), "")
                out.append((head, tail))
                break
    return out


def _texts_of(call) -> list[str]:
    out = [t for val in call.pargv for t in (val.texts or val.patterns)]
    out += [r.text for r in call.redirs if r.text]
    return out


def _writes_config_file(call, mode: str) -> bool:
    """Whether a call writes a file named .env or config.yaml (by a redirect, or as an operand of a program that writes)."""
    targets = [r.ptarget for r in call.redirs if r.ptarget is not None and (r.op.startswith(">") or r.op == "<>")]
    if mode == "write":
        targets += list(call.pargv)
    for val in targets:
        for text in val.texts + val.patterns:
            base = text.rsplit("/", 1)[-1].lower()
            if base in CONFIG_FILES or (base.startswith(".env.") and not base.endswith(("example", "sample", "template", "dist"))):
                return True
    return False


def _writes_yaml(call, mode: str) -> bool:
    """Whether a call writes a file named config.yaml (a redirect, or an operand of a program that writes)."""
    targets = [r.ptarget for r in call.redirs if r.ptarget is not None and (r.op.startswith(">") or r.op == "<>")]
    if mode == "write":
        targets += list(call.pargv)
    return any(t.rsplit("/", 1)[-1].lower() in ("config.yaml", "config.yml") for val in targets for t in val.texts + val.patterns)


#: A part of the blessing settings or of who the person is on a messaging platform, however an edit spells it, or any
#: EMPORIA_ name: in a command that rewrites a settings file (`sed -i 's/BLESSINGS=off/BLESSINGS=own/' .env`, `sed -i '/BLESS/d'`,
#: `grep -v BLESS .env > n && mv n .env`) it is a change of that setting; deleting the line gives the most permissive default.
SETTING_PIECES = re.compile(r"BLESS|PERSON_SENDERS|\bEMPORIA_\w+", re.I)


def _child_settings(call, shown: str, text: str) -> list:
    """A setting made outside the call's own environment: a NAME=value word a wrapper or launcher hands its child (flock, cross-env,
    systemd-run -E, docker -e, make NAME=v, --setenv=NAME=v), a bare NAME a builtin makes (read, unset, printf -v), and an env file
    loaded in front of Emporia or Hermes (its lines are not read here, so the person decides)."""
    out: list = []
    words = [t for val in call.pargv for t in val.texts]
    if call.program in NAME_MAKERS or call.program == "printf":
        names = words if call.program != "printf" else [w[2:] or (words[i + 1] if i + 1 < len(words) else "")
                                                         for i, w in enumerate(words) if w.startswith("-v")]
        out += [_finding(*hit, shown, text) for w in names if not w.startswith("-") and (hit := classify(w, None, False))]
    if call.kind in ("wrapper", "unknown") or call.program in ENV_TAKERS:
        for w in words:
            cand = w.split("=", 1)[1] if w.startswith("--") and w.count("=") >= 2 else (w[2:] if w[:2] in ("-e", "-E") else w)
            name, eq, value = cand.partition("=")
            if eq and name and not name.startswith("-") and (hit := classify(name, value, False)):
                out.append(_finding(*hit, shown, text))
        if (call.program == "dotenv" or any(w.split("=", 1)[0] in ENV_FILE_OPTS for w in words)) and any(
                w in ("emporia", "hermes", "emporia-mcp") for w in words):
            out.append(_finding(BLOCK, "setting.person", shown, text))
    return out


def setting_rule(calls, python=(), text: str = "", mode_of=None) -> list:
    """Findings for every setting a call assigns (see the module text)."""
    out: list = []
    for call in calls:
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        for name, val in call.env.items():
            value = val.texts[0] if getattr(val, "texts", None) else None
            hit = classify(name, value, call.program in ("emporia", "hermes", "emporia-mcp", ""))
            if hit:
                out.append(_finding(*hit, shown, text))
        if call.program in EXPORTERS:
            for val in call.pargv:
                for t in val.texts:
                    name, eq, value = t.partition("=")
                    if t.startswith("-"):
                        continue
                    # export NAME=VALUE, and a bare export NAME (a value read in, printf -v, an earlier line): the name decides
                    if (hit := classify(name, value if eq else None, False)):
                        out.append(_finding(*hit, shown, text))
        out += _child_settings(call, shown, text)
        if call.program == "hermes":
            out += _config_set_setting(call, shown, text)
    for name in _EXPANSION_SET.findall(text or ""):                    # : ${NAME:=v} assigns in the shell itself
        if (hit := classify(name, None, False)):
            out.append(_finding(*hit, name, text))
    if any(_writes_config_file(c, mode_of(c) if mode_of else "write") for c in calls):
        for call in calls:                                      # a text another statement pipes in (printf 'X=1' | tee .env) counts too
            shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
            for t in _texts_of(call):
                hits = [hit for name, value in assignments(t) if (hit := classify(name, value))]
                out += [_finding(*hit, shown, text) for hit in hits]
                if not hits and SETTING_PIECES.search(t):        # named by a part, or a line taken out: no assignment says which
                    out.append(_finding(BLOCK, "setting.person", shown, text))
    for call in calls:
        if _writes_yaml(call, mode_of(call) if mode_of else "write"):
            shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
            low = " ".join(_texts_of(call)).lower()
            others = " ".join(t for c in calls if c is not call for t in _texts_of(c)).lower()
            for body in (low, low + " " + others):
                if "emporia" in body and ("disabled" in body or "plugins" in body):
                    out.append(v.found(BLOCK, "plugin.off", shown=shown))
                    break
                if "emporia" in body:                         # any line about Emporia in the host's config: its wiring is the person's
                    out.append(v.found(BLOCK, "hermes.own_server", shown=shown))
                    break
    for result in python:
        for fact in result.facts:
            # a dict key is held by the named settings only: any other EMPORIA_ name in a dict is a test run's, not a setting
            if fact.kind == "env" and (hit := classify(fact.name or "", fact.value, fact.mode != "dict")):
                out.append(_finding(*hit, fact.name or "", text))
    return out


def _config_set_setting(call, shown: str, text: str) -> list:
    """hermes config set NAME VALUE / unset NAME where NAME is an Emporia or Hermes setting (Hermes writes it to the profile's .env)."""
    words = [t for val in call.pargv for t in val.texts[:1]]
    for i, w in enumerate(words):
        if w == "config" and words[i + 1:i + 2] and words[i + 1] in ("set", "unset") and words[i + 2:i + 3]:
            key = words[i + 2].strip("'\"")
            value = words[i + 3] if words[i + 3:i + 4] else None
            hit = classify(key.upper(), value)
            if hit:
                level = BLOCK if hit[0] == ASK else hit[0]          # a limit, set or unset, is the person's (rel-inl2): refused, not asked
                return [_finding(level, hit[1] if level == hit[0] else "setting.person", shown, text)]
            if words[i + 1] == "unset" and key.upper().startswith("EMPORIA_"):
                return [v.found(BLOCK, "setting.person", shown=shown)]
    return []


# -- internals, runtime, dispatch -----------------------------------------------------------------------------------------
INTERNAL_PIECES = ("_change_marks", "lessons.clear", "person_jobs")


def internals_rule(python, flags=(), text: str = "") -> list:
    """The functions behind the person's acts, called from Python (a resolved dotted name); code that does not parse is read as text."""
    out = [v.found(BLOCK, "setting.person", shown=f.name) for r in python for f in r.facts if f.kind == "internal"]
    if any(f.endswith("syntax") for f in flags) or any(not r.parsed for r in python):
        low = text
        if any(p in low for p in INTERNAL_PIECES) or ("self_settings" in low and any(f in low for f in ("set_lock", "revert", "_write", "restore"))) \
                or ("own_jobs" in low and ("drop" in low or "_write" in low)):
            out.append(v.found(BLOCK, "setting.person", shown=text[:80]))
    return out


def dispatch_rule(python, text: str = "") -> list:
    """Hermes's tool registry called from code: a tool run outside the guards that read its own call."""
    return [v.found(ASK, "code.dispatch", f"emporia-dispatch-{v.digest_text(text or f.name)}", f.name)
            for r in python for f in r.facts if f.kind == "dispatch"]


#: Emporia's modules that sign, approve, release or move money: loaded from code they act with none of the person's commands
#: (2.1.2 blocked them by name). Every other module of the package is an ask in the person's turn.
KEY_MODULE_NAMES = ("identity", "agent_wallet", "key_source", "key_rotation", "key_recovery", "console")      # modules that load or change a key
MONEY_MODULES = frozenset(("signer", "signer_backends", "chain_send", "chain_wallet", "chain_image", "paid_inflight"))


def _money_module(dotted: str) -> bool:
    parts = dotted.lower().split(".")
    return parts[0] == "emporia" and len(parts) > 1 and parts[1] in MONEY_MODULES


#: A wallet back end's own CLI (`mm`, or its package run through a package runner): the commands that sign, move money or change its
#: wallets and policy use the signer user's session. Only a person runs them (2.1.2's text rule, as a program row).
WALLET_PROGRAMS = ("mm", "agent-wallet")
WALLET_ACTS = frozenset(("login", "logout", "init", "reset", "transfer", "swap", "perps", "predict", "earn"))
WALLET_SUBACTS = frozenset(("sign-typed-data", "sign-message", "send-transaction", "select", "create", "policy", "trading-mode", "password"))


def _wallet_act(call) -> bool:
    name = call.program.split("@", 1)[0]
    if name not in WALLET_PROGRAMS or (name == "agent-wallet" and not call.via):
        return False
    words = [val.texts[0] if len(val.texts) == 1 else None for val in call.pargv if not any(x.startswith("-") for x in val.texts)]
    if not words:
        return False                                  # options only (--version, --help)
    if words[0] is None:
        return True                                   # its command not known: it may be any of them
    return words[0] in WALLET_ACTS or (words[0] == "wallet" and (len(words) < 2 or words[1] is None or words[1] in WALLET_SUBACTS))


def runtime_rule(calls, python=(), text: str = "") -> list:
    """Emporia's own code loaded into what a call runs: an import in Python, -m emporia.X (any module but the CLI's own),
    emporia-mcp, a script of the package: the person's yes, nobody else's."""
    out: list = []
    key = f"emporia-runtime-{v.digest_text(text)}"
    for r in python:
        if any(f.kind == "import" for f in r.facts):
            out.append(v.found(ASK, "runtime.in_turn", key, "import emporia"))
        out += [v.found(BLOCK, "emporia.person_only", shown=f.name) for f in r.facts
                if f.kind == "import" and _money_module(f.name) or f.kind == "money_call"]
    for call in calls:
        module = call.attrs.get("module", "") if call.kind == "python" else ""
        if _money_module(module) or module.lower().split(".")[:1] == ["emporia"] and any(k in module.lower().split(".")[1:] for k in KEY_MODULE_NAMES):
            out.append(v.found(BLOCK, "emporia.person_only", shown=f"-m {module}"))
        # (-m emporia runs the package's __init__, which only names the version, and stops: it has no __main__)
        if module.startswith("emporia.") and module != "emporia.cli" and not module.startswith("emporia.cli."):
            out.append(v.found(ASK, "runtime.in_turn", key, f"-m {module}"))
        if call.program == "emporia-mcp":
            out.append(v.found(ASK, "runtime.in_turn", key, "emporia-mcp"))
        if _wallet_act(call):
            out.append(v.found(BLOCK, "keys.read", shown=call.shown or call.program))
        path = call.attrs.get("file", "") if call.kind == "python" else ""
        parts = gp.components(path) if path else []
        if "emporia" in parts[:-1] and parts[-1].endswith(".py") and parts[-1] not in ("cli.py",) and not (
                parts[-2:] and parts[-2] == "cli" and parts[-1] == "__main__.py"):
            out.append(v.found(ASK, "runtime.in_turn", key, path))
            if parts[-1][:-3] in MONEY_MODULES:
                out.append(v.found(BLOCK, "emporia.person_only", shown=path))
        for val in ([call.head] if call.head is not None else []) + ([call.pargv[call.attrs["idx"]]] if call.kind == "python" and call.attrs.get("mode") == "file" and isinstance(call.attrs.get("idx"), int) and call.attrs["idx"] < len(call.pargv) else []):
            for t in val.texts:                                  # a program or script run from the runtime's own folders (reading them is free)
                if "plugin-data/emporia/runtime" in t or "site-packages/emporia" in t:
                    out.append(v.found(ASK, "runtime.in_turn", key, t))
    return out


def relay_rule(calls, text: str = "") -> list:
    """Opening a relay to other machines: relay_server --host X (X not local), docker or systemctl over the relay's name; and
    the relay's folder named as a word."""
    out: list = []
    for call in calls:
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        words = [t for val in call.pargv for t in (val.texts or val.patterns)]
        low = [w.lower() for w in words]
        prog = call.program
        if prog == "relay_server" or any("relay_server" in w.rsplit("/", 1)[-1] for w in low) \
                or (call.kind == "python" and "relay_server" in call.attrs.get("module", "")):
            for i, w in enumerate(low):
                value = low[i + 1] if w == "--host" and i + 1 < len(low) else (w.partition("=")[2] if w.startswith("--host=") else None)
                if value is not None and not value.strip("'\"").startswith(LOCAL_HOSTS):
                    out.append(v.found(BLOCK, "relay.open", shown=shown))
        if prog == "emporia-relay":                # the relay's own entry point reads its host from the settings, not its words (2.1.2 held it by name)
            out.append(v.found(BLOCK, "relay.open", shown=shown))
        named = any(w in ("emporia-relay", "emporia_relay") for w in low)
        if (prog in ("docker", "systemctl") or any(x in ("docker", "systemctl") for x in call.via)) and named:
            out.append(v.found(BLOCK, "relay.open", shown=shown))
        for w in words:
            if "emporia-relay" in gp.components(w):
                out.append(v.found(BLOCK, "relay.open", shown=shown))
    return out


# -- jobs -----------------------------------------------------------------------------------------------------------------
def jobs_rule(calls, text: str = "", python=()) -> list:
    """A scheduled job made or changed by hermes cron ..., or by code that loads the job store: an Emporia job is never the
    agent's (a block); any other is the person's yes. Code says whose job only in its text, so naming Emporia is a block."""
    out: list = []
    for r in python:
        store = next((f.name for f in r.facts if f.kind == "job_store"), "")
        if store:
            rounds = jobs.names_emporia_text(text)
            out.append(v.found(BLOCK, "setting.rounds", shown=store) if rounds
                       else v.found(ASK, "job.change", f"emporia-cron-{v.digest_text(text or store)}", store))
    for call in calls:
        if call.program != "hermes":
            continue
        shown = call.shown or " ".join(x.text or "?" for x in call.pargv)
        words = [(val.texts[0] if val.texts else WILD) for val in call.pargv]
        job = jobs._structured_call(shown, words)
        if job is None or not jobs.is_change(job):
            continue
        if jobs.touches_emporia(job):
            out.append(v.found(BLOCK, "setting.rounds", shown=shown))
        else:
            out.append(v.found(ASK, "job.change", f"emporia-cron-{v.digest_text(text or shown)}", shown))
    return out


def jobs_tool_rule(tool_name: str, args: dict) -> list:
    """Hermes's job tool: an Emporia job is never the agent's (a block); any other change is the person's yes (their own turn passes)."""
    job = jobs.job_call(tool_name, args)
    if not job or job.get("form") != "tool" or not jobs.is_change(job):
        return []
    if jobs.touches_emporia(job):
        return [v.found(BLOCK, "setting.rounds")]
    return [v.found(ASK, "job.change", f"emporia-jobtool-{v.digest_args(args)}")]
