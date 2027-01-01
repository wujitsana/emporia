"""Which Hermes profile is this, and where is everything in it: the one answer for the plugin and the runtime.

Hermes names its active profile one way (`hermes_constants.get_hermes_home()`: a context-local override first, then
`HERMES_HOME`). Emporia used to name it eleven ways, three of which never looked at the active profile at all (where
the code sits, `$HOME`, an import-time default). This file is the single rule. Everything else asks it.

Shape: standard library only, no `emporia` import, no relative import, every Hermes import lazy and optional, no
process, no network, and no file written except through `ensure()`. That loads it as a bare file, inside the
runtime's interpreter and inside Hermes's, and gives the install scan nothing to flag. The plugin folder holds the
canonical copy; `src/emporia/profile_paths.py` is the same bytes (a test keeps them equal), because the plugin
cannot import `emporia` and a catalog install keeps the runtime in another folder.

Rules, in one place:
  * the active profile is what Hermes says it is for this call; never `~`, never where the code sits;
  * a setting that names another profile (`EMPORIA_DOTENV`, a keys folder in the usual shape) than the active one
    is an error, not a guess (`WrongProfile`);
  * the ROOT profile (Hermes's `default`, `/opt/data` in the container) is read freely and written only where a
    person set Emporia up in it; bulk commands loop `all_agents()`, which never holds a root that is not an agent;
  * a write goes through `writable()` / `ensure()`.
"""


import os
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

try:
    from . import host                                # the runtime's Hermes reads (its `host.py`)
except ImportError:                                  # the plugin, or loaded as a bare file: its neighbor, by path
    import importlib.util as _ilu
    # Without a `host.py`: what a caller that may ask Hermes put there (the dashboard), else `plain_host.py`, which
    # answers as where there is no Hermes.
    host = sys.modules.get("emporia_host")
    _reads = Path(__file__).with_name("host.py")
    if not _reads.is_file() and host is None:
        _reads = Path(__file__).with_name("plain_host.py")
    if _reads.is_file():
        _spec = _ilu.spec_from_file_location("emporia_host", _reads)
        host = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(host)

DEFAULT = "default"
#: Hermes's profile-id shape (`hermes_cli/profiles.py`): lowercase, digits, `-`, `_`, at most 64.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
#: A person who set Emporia up in the root profile on purpose, or a test that writes a throwaway root, says so here.
ALLOW_ROOT = "EMPORIA_ALLOW_ROOT"
#: A developer's checkout: read the `.env` of the profile that holds the code (`config.load_profile_dotenv`).
DEV_DOTENV_WALK = "EMPORIA_DEV_DOTENV_WALK"


class WrongProfile(RuntimeError):
    """The profile is unknown, ambiguous, or not one this write may touch. The message says what to do."""


class NoKeysDir(WrongProfile, AttributeError):
    """No keys folder is known (an AttributeError too, so `getattr(module, "KEY_DIR", default)` sees "unset")."""


@dataclass(frozen=True)
class Home:
    path: Path        # the Hermes home: <root>/profiles/<name>, or the root itself
    root: Path        # the Hermes root
    name: str         # DEFAULT for the root
    is_root: bool

    # ── every path inside a profile, spelled once ──
    @property
    def config(self) -> Path:
        return self.path / "config.yaml"

    @property
    def dotenv(self) -> Path:          # a path only: read it through Hermes (profile_env), never open it here
        return self.path / ".env"

    @property
    def jobs(self) -> Path:
        return self.path / "cron" / "jobs.json"

    @property
    def scripts(self) -> Path:
        return self.path / "scripts"

    @property
    def plugin(self) -> Path:
        return self.path / "plugins" / "emporia"

    @property
    def data(self) -> Path:
        return self.path / "plugin-data" / "emporia"

    @property
    def runtime(self) -> Path:
        return self.data / "runtime"

    @property
    def user_home(self) -> Path:       # Hermes's subprocess HOME
        return self.path / "home"

    @property
    def default_keys(self) -> Path:
        return self.path / "home" / ".hermes" / "keys"

    def file(self, *parts: str) -> Path:
        """A path under this profile's Emporia data folder; `..`, an empty part and an absolute part are refused."""
        for part in parts:
            if not part or part in (".", "..") or os.path.isabs(part) or ".." in Path(part).parts:
                raise ValueError(f"not a path under the profile's data folder: {part!r}")
        return self.data.joinpath(*parts)

    def keys_dir(self, settings: Mapping[str, str] | None = None) -> Path:
        """The keys folder: the setting `EMPORIA_KEYS_DIR` when it is given and set (an explicit path wins), else the
        profile's own. Never `~/.hermes/keys`."""
        given = str((settings or {}).get("EMPORIA_KEYS_DIR", "") or "").strip()
        return Path(given).expanduser() if given else self.default_keys

    def is_agent(self) -> bool:
        """Whether a person set Emporia up here: a setup mark, a record of its own, a keys folder, or its MCP server in
        the config. (Read-only; the config is scanned as text, not parsed.)"""
        if (self.data / "made-by-setup").is_file() or (self.data / "emporia.json").is_file() or self.default_keys.is_dir():
            return True
        try:
            if self.config.stat().st_size > 1_000_000:
                return False
            text = self.config.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        block = re.search(r"(?m)^mcp_servers:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", text + "\n")
        return bool(block and re.search(r"(?m)^[ \t]+emporia[ \t]*:", block.group(1)))

    def legacy(self) -> tuple[Path, ...]:
        """Where 2.1.2 and older kept a record outside the data folder: read, never written."""
        return (self.path / "emporia_turns.json", self.path / "emporia_house.json")


def _clean(value: str) -> str:
    return (value or "").strip()


def of(path: Path | str) -> Home:
    """The Home for a Hermes home directory (structure only; nothing is read)."""
    p = Path(path).expanduser()
    if p.parent.name == "profiles":
        return Home(p, p.parent.parent, p.name, False)
    return Home(p, p, DEFAULT, True)


def _same(a: Path | str, b: Path | str) -> bool:
    return os.path.realpath(os.fspath(a)) == os.path.realpath(os.fspath(b))


def inside_hermes(env: Mapping[str, str] | None = None) -> bool:
    """True when Hermes runs this process: the plugin handed it its profile's `.env` path (`EMPORIA_DOTENV`), or
    `HERMES_HOME` is set and the process is not an agent-directory one (a keys folder with `agent.json`, or a client
    other than `hermes-plugin` named in `EMPORIA_CLIENT`)."""
    e = os.environ if env is None else env
    if _clean(e.get("EMPORIA_DOTENV", "")):
        return True
    if not _clean(e.get("HERMES_HOME", "")):
        return False
    keys = _clean(e.get("EMPORIA_KEYS_DIR", ""))
    named = _clean(e.get("EMPORIA_CLIENT", "")).lower()
    return not ((keys and (Path(keys).expanduser() / "agent.json").is_file()) or (named and named != "hermes-plugin"))


#: Hermes modules this interpreter does not have: Python does not cache a failed import, and the guard asks for the
#: home once per statement it reads (thousands in a long text), so a missing one is tried once per process. A module
#: put in `sys.modules` later (a test's stand-in) is still tried.
_MISSING: set[str] = set()


def _worth_trying(name: str) -> bool:
    return name not in _MISSING or name in sys.modules


def _from_hermes() -> str:
    """The home Hermes holds for this call (its secret scope, else its override-aware home), "" without Hermes."""
    if _worth_trying("agent.secret_scope"):
        try:
            held = host.current_secret_scope_home()
            if held:
                return str(held)
        except ImportError:
            _MISSING.add("agent.secret_scope")
        except WrongProfile:                         # Hermes is here and cannot say: HERMES_HOME may be another profile's
            raise
        except Exception:  # noqa: BLE001 — an older Hermes: the next source answers
            pass
    if _worth_trying("hermes_constants"):
        try:
            return str(host.hermes_home())
        except ImportError:
            _MISSING.add("hermes_constants")
        except WrongProfile:
            raise
        except Exception:  # noqa: BLE001 — no Hermes in this interpreter (the runtime): HERMES_HOME as Hermes handed it
            pass
    return ""


def _shaped_home(keys: str) -> Path | None:
    """X from a keys folder `<X>/home/.hermes/keys`, else None."""
    p = Path(keys).expanduser()
    if p.name == "keys" and p.parent.name == ".hermes" and p.parent.parent.name == "home":
        return p.parent.parent.parent
    return None


def _cross_check(home: Home, e: Mapping[str, str]) -> None:
    """The settings that name a profile must name this one."""
    dotenv = _clean(e.get("EMPORIA_DOTENV", ""))
    if dotenv and not _same(Path(dotenv).expanduser().parent, home.path):
        other = Path(dotenv).expanduser().parent
        raise WrongProfile(f"This process is for the profile {home.name!r} ({home.path}) but EMPORIA_DOTENV names {other}"
                           f" (a profile copied with another's settings?). Set EMPORIA_DOTENV to {home.dotenv}"
                           f" and EMPORIA_KEYS_DIR to this profile's own keys folder, or run `hermes -p NAME emporia setup`.")
    keys = _clean(e.get("EMPORIA_KEYS_DIR", ""))
    shaped = _shaped_home(keys) if keys else None
    if shaped is not None and not _same(shaped, home.path):
        raise WrongProfile(f"This process is for the profile {home.name!r} ({home.path}) but EMPORIA_KEYS_DIR names {keys},"
                           f" another profile's keys. Set it to {home.default_keys} or to a folder you chose for this agent.")


def active(env: Mapping[str, str] | None = None) -> Home | None:
    """The profile this call is for. With no `env`: Hermes's answer for this call (secret-scope home, else its
    override-aware home), else `HERMES_HOME` as Hermes handed it to this process. With an `env`, that mapping only.
    When `EMPORIA_DOTENV` is the only thing that names a profile (a 2.1.2 server), its folder. None when nothing
    does (outside Hermes). Raises WrongProfile when settings name a different profile. Never `~`, never where the
    code sits; resolved on every call."""
    e = os.environ if env is None else env
    raw = _from_hermes() if env is None else ""      # inside Hermes's own interpreter this is Hermes's word
    if not raw:
        if not inside_hermes(e):
            return None                              # a host that only inherited HERMES_HOME is not Hermes
        dotenv = _clean(e.get("EMPORIA_DOTENV", ""))
        raw = _clean(e.get("HERMES_HOME", "")) or (str(Path(dotenv).expanduser().parent) if dotenv else "")
        if not raw:
            return None
    home = of(raw)
    _cross_check(home, e)
    return home


def active_path(env: Mapping[str, str] | None = None) -> Path | None:
    """The active profile's folder, or None when nothing names one or the settings disagree (a reader's answer; the
    server's start-up check, `check_agreement`, is where a disagreement stops it)."""
    try:
        home = active(env)
    except WrongProfile:
        return None
    return home.path if home else None


def need(env: Mapping[str, str] | None = None) -> Home:
    """`active()`, and WrongProfile when nothing names a profile."""
    home = active(env)
    if home is None:
        raise WrongProfile("No Hermes profile is active for this call. Run it as `hermes -p NAME emporia ...`, or set"
                           " HERMES_HOME to the agent's profile folder.")
    return home


def root_hint(env: Mapping[str, str] | None = None) -> Path | None:
    """The Hermes root this process belongs to: the active profile's, else the root `HERMES_HOME` names."""
    home = active(env)
    return home.root if home else None


def for_profile(name: str, root: Path | None = None) -> Home:
    """A profile by Hermes's name for it (`default` is the root). `root` is the active profile's root unless given;
    the code's location is used by no one to pick a profile."""
    name = _clean(name)
    if name != DEFAULT and not NAME_RE.match(name):
        raise WrongProfile(f"{name!r} is not a Hermes profile name (lowercase letters, digits, - and _).")
    base = root if root is not None else root_hint()
    if base is None:
        raise WrongProfile(f"Cannot find the Hermes root for profile {name!r}: run it as `hermes -p {name} emporia ...`"
                           " or set HERMES_HOME to the Hermes root.")
    base = Path(base)
    return of(base) if name == DEFAULT else of(base / "profiles" / name)


def command_profile(given: str = "", root: Path | None = None) -> Home:
    """The one rule for "which profile is this command about": the name given, else the active profile; stops, saying
    so, when neither names an agent."""
    if _clean(given):
        return for_profile(given, root)
    home = active()
    if home is None or (home.is_root and not _allowed_root(home)):
        raise WrongProfile("Say which agent: run `hermes -p NAME emporia ...`, or pass NAME"
                           " (no agent profile is active here" + (f"; {home.path} is the root profile" if home else "") + ").")
    return home


def _allowed_root(home: Home) -> bool:
    return bool(_clean(os.environ.get(ALLOW_ROOT, "")) == "1" or home.is_agent())


def writable_root_ok(path: Path | str) -> bool:
    """Whether a home may be handed to a worker as its profile: any named profile, or a root where Emporia is set up."""
    home = of(path)
    return not home.is_root or _allowed_root(home)


def writable(home: Home, *, by: str = "person") -> Home:
    """The gate before any write. The root profile is refused unless a person set Emporia up in it; an agent's own
    writes (`by="agent"`) go only to the active profile."""
    if home.is_root and not _allowed_root(home):
        raise WrongProfile(f"{home.path} is the root Hermes profile and Emporia is not set up in it, so nothing is written"
                           " there. Run it for an agent: `hermes -p NAME emporia ...`.")
    if by == "agent":
        now = active()
        if now is None or not _same(now.path, home.path):
            raise WrongProfile(f"An agent writes only its own profile's folder, not {home.path}.")
    return home


def ensure(home: Home, path: Path | str, *, by: str = "person") -> Path:
    """`writable()`, then make the folder `path` (parents too) through Hermes's guard where it has one: Hermes 0.23.3+
    refuses to bring back the home of a deleted profile; an older one lacks the call and keeps the plain `mkdir`."""
    writable(home, by=by)
    return _mkdir(Path(path))


def _mkdir(path: Path) -> Path:
    try:
        guarded = host.mkdir_under_hermes_home() if host is not None else None
    except ImportError:
        guarded = None
    if guarded is None:
        path.mkdir(parents=True, exist_ok=True)
    else:
        guarded(path)
    return path


def owner_of(path: Path | str) -> Home | None:
    """The profile a path to be written belongs to: a path under `<root>/profiles/<name>` belongs to that named
    profile (setup makes the folders of a profile it is creating); any other path under the active profile's root
    belongs to the root; a path outside every Hermes home belongs to none."""
    p = Path(os.path.abspath(os.fspath(Path(path).expanduser())))
    for a in (p, *p.parents):
        if a.parent.name == "profiles":
            return of(a)
    now = active()
    if now is not None and (p == now.root or now.root in p.parents):
        return of(now.root)
    return None


def ensure_path(path: Path | str, *, by: str = "person") -> Path:
    """Make the folder `path` (parents too) after `writable()` has passed the profile it belongs to (`owner_of`)."""
    owner = owner_of(path)
    return ensure(owner, path, by=by) if owner is not None else _mkdir(Path(path))


def all_agents(root: Path) -> list[Home]:
    """Every Emporia agent under a Hermes root: what bulk commands loop over. The root is in it only when it is one."""
    out = []
    top = of(root)
    if top.is_agent():
        out.append(top)
    try:
        found = sorted((root / "profiles").iterdir())
    except OSError:
        found = []
    out += [h for p in found if p.is_dir() and NAME_RE.match(p.name) and (h := of(p)).is_agent()]
    return out


def profiles(root: Path) -> list[Home]:
    """Every Hermes profile under a root that has a config (the root first)."""
    top = of(root)
    named = sorted(p.parent for p in (root / "profiles").glob("*/config.yaml"))
    return ([top] if top.config.exists() else []) + [of(p) for p in named]


def of_path(path: Path | str) -> Home | None:
    """The profile a keys folder, a `.env` or any file inside a profile belongs to: the nearest parent that is a
    Hermes home (has a `config.yaml`), not where the code sits."""
    p = Path(path).expanduser()
    shaped = _shaped_home(str(p))
    if shaped is not None:
        return of(shaped)
    for parent in (p, *p.parents):
        if (parent / "config.yaml").exists():
            return of(parent)
    return None


def containing_profile(path: Path | str) -> Path | None:
    """The nearest parent of a file that has a `config.yaml` (a checkout's profile). For "where is this checkout" only."""
    for parent in Path(path).resolve().parents:
        if (parent / "config.yaml").exists():
            return parent
    return None


def key_dirs(root: Path) -> list[Path]:
    """Every profile's keys folder that exists."""
    return [h.default_keys for h in profiles(root) if h.default_keys.is_dir()]


def child_env(home: Home, settings: Mapping[str, str] | None = None) -> dict[str, str]:
    """What a child process is handed: its profile, its keys folder, and no `.env` walk."""
    out = {"HERMES_HOME": str(home.path), "EMPORIA_KEYS_DIR": str(home.keys_dir(settings)), "EMPORIA_NO_DOTENV": "1"}
    return out


# ── the keys folder ──

_KEYS_OVERRIDE: ContextVar[Path | None] = ContextVar("emporia_keys_override", default=None)


@contextmanager
def keys_in(folder: Path | str) -> Iterator[Path]:
    """Sign and read keys from `folder` for the duration of the block (replaces swapping a module global). Held per
    thread / task (a context variable), so another thread's signing never sees it."""
    folder = Path(folder).expanduser()
    token = _KEYS_OVERRIDE.set(folder)
    try:
        yield folder
    finally:
        _KEYS_OVERRIDE.reset(token)


def keys_override() -> Path | None:
    """The folder of the innermost `keys_in` block, else None."""
    return _KEYS_OVERRIDE.get()


def key_dir(env: Mapping[str, str] | None = None) -> Path:
    """The keys folder for this call: a `keys_in` block, else `EMPORIA_KEYS_DIR`, else the active profile's own. Without
    either it stops and names the setting; it never falls to `~/.hermes/keys`. A folder in the profile shape
    (`<X>/home/.hermes/keys`) must belong to the active profile; any other explicit folder is the person's word."""
    held = _KEYS_OVERRIDE.get()
    if held is not None:
        return held
    e = os.environ if env is None else env
    given = _clean(e.get("EMPORIA_KEYS_DIR", ""))
    if given and _shaped_home(given) is None:
        return Path(given).expanduser()
    home = active(env)
    if given:
        return Path(given).expanduser()
    if home is not None:
        if home.is_root and not _allowed_root(home):
            raise NoKeysDir(f"{home.path} is the root Hermes profile and Emporia is not set up in it, so no keys are kept"
                            " there. Run it for an agent (`hermes -p NAME emporia ...`) or set EMPORIA_KEYS_DIR.")
        return home.default_keys
    old = Path("~/.hermes/keys").expanduser()
    held_there = ""
    try:
        if next(old.glob("*.priv"), None) is not None:
            held_there = f" 2.1.2 kept keys in {old} when nothing was set, and there are some there: name that folder to go on using them."
    except OSError:
        pass
    raise NoKeysDir("No keys folder is set: EMPORIA_KEYS_DIR is empty and no Hermes profile is active. Set"
                    " EMPORIA_KEYS_DIR to the agent's keys folder (or run `emporia agent init` for an agent outside Hermes)."
                    + held_there)


def check_agreement(env: Mapping[str, str] | None = None) -> None:
    """The start-up check of a server that signs: HERMES_HOME, EMPORIA_DOTENV and EMPORIA_KEYS_DIR name one profile.
    Raises WrongProfile naming the mismatch (a profile cloned with another's absolute paths); returns when they agree
    or when nothing names a Hermes profile."""
    active(env)


# ── the signer ──

def signer_dir(env: Mapping[str, str] | None = None) -> Path:
    """The signer's folder, one answer whoever asks: `EMPORIA_SIGNER_DIR`; else `<root>/profiles/.signer` of the active
    profile's root when it exists; else an existing `~/.emporia-signer` (2.1.2 and older kept it there: found, never
    moved); else `<root>/profiles/.signer` for a new signer. Never made under `~`."""
    e = os.environ if env is None else env
    given = _clean(e.get("EMPORIA_SIGNER_DIR", ""))
    if given:
        return Path(given).expanduser()
    home = active(env)
    canonical = home.root / "profiles" / ".signer" if home is not None else None
    if canonical is not None and canonical.is_dir():
        return canonical
    old = Path(os.path.expanduser("~/.emporia-signer"))
    if old.is_dir():
        return old
    if canonical is None:
        raise WrongProfile("No signer folder is set: EMPORIA_SIGNER_DIR is empty and no Hermes profile is active.")
    return canonical
