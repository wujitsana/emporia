"""`hermes emporia`: install Emporia's runtime and set this profile up (P295).

The plugin itself is what the catalog installs: hooks, the platform, the
skills, the dashboard tab. The agent's tools (the Emporia MCP server), the
bridge and the console are Emporia's Python package, its *runtime*:

* **From the catalog**, ``hermes emporia setup`` clones Emporia at the commit
  pinned in ``emporia_source.json`` into ``<HERMES_HOME>/plugin-data/emporia/
  runtime`` (one fetch of that commit, no history) and makes its virtualenv there
  (``uv sync``, or ``venv`` + ``pip``) with the agent's packages only (no relay
  server packages); uv's and pip's package caches are the user's own, shared by
  every profile, so a second profile installs from disk. It never changes the plugin's own files, and the runtime moves only when
  the plugin is updated to a release pinning another commit.
* **From a checkout** of the Emporia repo (this folder inside it), the
  checkout is the runtime: nothing is cloned.

It asks which profile becomes the agent — a new one (recommended: a
marketplace agent's terminal and file tools are off) or this one — then runs
the runtime's ``emporia setup agent <profile>``: the relay to join, the agent's
name there, its role, where its keys live, its wallet and limits. A new
profile gets the plugin through Hermes's own ``hermes -p NAME plugins install``.
Only the chosen profile is written. That runtime knows it came from the catalog (it sits in plugin-data)
and never copies plugin files. Without a terminal it asks nothing and says which flags to pass.

Network: github.com (the clone) and PyPI (its dependencies), then the relay
the agent is set up for. Nothing is sent anywhere else.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
from datetime import UTC

try:
    from . import _common, name_words, profile_mark, runtime_swap
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbors, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    def _neighbor(name: str):
        spec = _ilu.spec_from_file_location(f"emporia_{name.strip('_')}", _Path(__file__).with_name(f"{name}.py"))
        spec.loader.exec_module(mod := _ilu.module_from_spec(spec))
        return mod
    _common, name_words, profile_mark, runtime_swap = (_neighbor("_common"), _neighbor("name_words"), _neighbor("profile_mark"),
                                                       _neighbor("runtime_swap"))
hermes_home, _setting, make_folder, AGENT_MARK = _common.home, _common.setting, _common.make_folder, _common.AGENT_MARK

HERE = Path(__file__).resolve().parent
SOURCE_FILE = HERE / "emporia_source.json"
#: The runtime's dependencies exported from uv.lock with every file's hash, in the runtime's
#: own checkout: what pip installs when there is no uv (scripts/pin_plugin_runtime.py --export).
LOCKED_REQUIREMENTS = Path("installer") / "runtime-requirements.txt"
_TIMEOUT_S = 900


# ── Where things are ─────────────────────────────────────────────────────────

def profile_name(home: Path | None = None) -> str:
    """Hermes's name for this profile: `default` for the root home."""
    return _common.profile_paths.of(home or hermes_home()).name


def checkout() -> Path | None:
    """The Emporia repo this plugin folder sits in, when it does (development)."""
    repo = HERE.parents[1]
    if _is_emporia(repo):
        return repo
    return None


def runtime_dir() -> Path:
    return _common.data_of() / "runtime"


def _root_refusal() -> str:
    agents = [h.name for h in _common.profile_paths.all_agents(_hermes_root()) if not h.is_root]
    own = ("; agent profiles here: " + ", ".join(agents) + f" (try `hermes -p {agents[0]} emporia ...`)") if agents else ""
    return ("this is the root Hermes profile and Emporia is not set up in it, so nothing is written there. Give the agent a "
            f"profile of its own: `hermes emporia setup --agent-profile NAME --relay URL`{own}")


def source() -> dict:
    """The Emporia commit this release of the plugin runs."""
    try:
        data = json.loads(SOURCE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _is_emporia(path: Path) -> bool:      # cli.py until 2.1.1, the cli/ package after
    return (path / "pyproject.toml").is_file() and any((path / "src" / "emporia" / m).is_file() for m in ("cli.py", "cli/__init__.py"))


def runtime() -> Path | None:
    """The Emporia runtime this profile runs: the checkout this plugin sits in;
    else the one its EMPORIA_PYTHON belongs to (a profile `setup` made shares
    the runtime of the profile that made it; a profile set up from a checkout
    runs that checkout); else the one in this profile's plugin-data."""
    found = checkout()
    if found:
        return found
    py = _setting("EMPORIA_PYTHON")
    if py:
        venv_root = Path(py).parent.parent.parent              # <runtime>/.venv/bin/python
        if _is_emporia(venv_root):
            return venv_root
    rt = runtime_dir()
    return rt if _is_emporia(rt) else None


def from_catalog(rt: Path) -> bool:
    """A runtime `hermes emporia setup` installed (in some profile's plugin-data),
    which follows this plugin's pinned commit — not a checkout someone develops in."""
    return rt.parent.name == "emporia" and rt.parent.parent.name == "plugin-data"


def python_of(rt: Path) -> Path:
    return rt / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


# ── Installing the runtime ───────────────────────────────────────────────────

class SetupFailed(Exception):
    pass


class NoRelease(SetupFailed):
    """This plugin build pins no commit of the runtime (a build before its first release)."""


class NoAgentProfile(NoRelease):
    """The runtime was to be fetched into the root Hermes profile, where Emporia is not set up: nothing is written there."""


_TOOL_ENV = _common.TOOL_ENV      # the one allowlist lives in _common.py (notices.py and the dashboard backend use it too)
# Only pip and uv get an index URL: it may embed credentials, so no other child (git included) gets one.
_INDEX_ENV = ("PIP_INDEX_URL", "UV_INDEX_URL")

# The Hermes variables a child needs to find its profile, and nothing else of Hermes's.
_HERMES_ENV = _common.HERMES_ENV
# The relay's own settings and names no agent runtime reads (as emporia.agent_env.RELAY_ONLY_NAMES).
_NOT_THE_RUNTIMES = frozenset({"EMPORIA_OPERATOR_PRIVATE_KEY", "EMPORIA_ALLOW_HOT_OPERATOR_KEY",
                               "EMPORIA_OPERATOR_SIGNER", "EMPORIA_OPERATOR_ADDRESS", "EMPORIA_SECRETS_DIR",
                               "EMPORIA_RELAY_ENV_FILE", "EMPORIA_RELAY_HOST", "EMPORIA_RELAY_PORT", "EMPORIA_PYTHON",
                               "EMPORIA_NO_DOTENV", AGENT_MARK})
# Only the family of the vault CLI a `cmd:` key source runs is handed on (as emporia.agent_env.VAULT_FAMILIES).
_VAULT_FAMILIES = {"op": ("OP_",), "bw": ("BW_",), "vault": ("VAULT_",), "doppler": ("DOPPLER_",),
                   "infisical": ("INFISICAL_",), "aws": ("AWS_",), "az": ("AZURE_",)}
_SOURCE_VARS = ("EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_ENCRYPTION_KEY_SOURCE", "EMPORIA_X402_EVM_KEY_SOURCE",
                "EMPORIA_X402_SOLANA_KEY_SOURCE", "EMPORIA_X402_PHRASE_SOURCE")
_ENV_REF = re.compile(r"^\s*env:\s*([A-Z][A-Z0-9_]*)\s*$")


#: A link to one of a relay's public pages, at the end of its path: what follows the relay's address in a pasted link.
_RELAY_PAGE = re.compile(r"/(?:(?:watch|replay|topics|p)/[^/]+(?:/feed(?:\.atom)?)?|browse/[a-z]+|agents\.txt|llms\.txt|health|log/state)$")


def normalize_relay(raw: str) -> str:
    """A relay as typed, made whole (as the runtime's `normalize_relay_url`, which this mirrors; the plugin imports
    nothing of Emporia): a bare host gets https://, a host on this machine without a scheme gets http://, an explicit
    http(s):// is kept; scheme and host are lower-cased; a link to one of the relay's pages gives the relay. "" when it is no relay address: no host, another scheme, a
    user name or password, a query or fragment, or 0.0.0.0."""
    from urllib.parse import urlparse
    url = (raw or "").strip().rstrip("/")
    if not url or url.lower() in ("http:", "https:") or any(c.isspace() for c in url):
        return ""
    if "://" not in url:
        host = urlparse("//" + url).hostname or ""
        url = ("http://" if host in ("localhost", "127.0.0.1", "::1") else "https://") + url
    try:
        parts = urlparse(url)
        parts.port  # noqa: B018 — the access is the check: it raises on a bad value
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None \
            or parts.password is not None or parts.query or parts.fragment or parts.hostname == "0.0.0.0":
        return ""
    return f"{parts.scheme}://{parts.netloc.lower()}{_RELAY_PAGE.sub('', parts.path)}"


def _profile_relay(name: str) -> str:
    """The relay an existing profile's agent is on (its EMPORIA_RELAY_URL: the MCP entry in its config.yaml), or ""."""
    if name == profile_name():
        return normalize_relay(_setting("EMPORIA_RELAY_URL"))
    m = re.search(r"EMPORIA_RELAY_URL:\s*['\"]?([^\s'\"]+)", _read(_profile_home(name) / "config.yaml"))
    return normalize_relay(m.group(1)) if m else ""


def _probe_relay(url: str) -> str:
    """"ok" when `url`/health answers as an Emporia relay (service "Emporia" and a relay_id; a closed relay tells a
    stranger only its relay_url), "other" for an answer that is something else, "down" for none. 5 seconds."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/health", timeout=5) as r:
            data = json.loads(r.read(65536))
    except Exception:  # noqa: BLE001 — any failure to reach the relay reports it as down
        return "down"
    if isinstance(data, dict) and data.get("service") == "Emporia" and (
            data.get("relay_id") or (data.get("access") == "closed" and data.get("relay_url"))):
        return "ok"
    return "other"


def _vault_families(sources: list[str]) -> tuple[str, ...]:
    """The families of every vault CLI named by any word of a `cmd:` source (a wrapper script or `sh -c`
    included); a source that names none gets no vault variable (a person who needs them names the CLI)."""
    out: list[str] = []
    for v in sources:
        if not v.startswith("cmd:"):
            continue
        try:
            argv = shlex.split(v[4:])
        except ValueError:
            argv = v[4:].split()
        words = [w for a in argv for w in (a, *re.split(r"[\s;&|()'\"`$<>=]+", a))]
        found: list[str] = []
        for w in words:
            found += _VAULT_FAMILIES.get(os.path.basename(w.rstrip("/")), ())
        out += found                     # a source that names no known vault CLI hands no vault variables
    return tuple(dict.fromkeys(out))


def _base_env() -> dict[str, str]:
    """What every child of `hermes emporia` is given (catalog rule 11): the search path, the
    home, the locale, the network's proxies and certificates, the caches, and where Hermes's
    profile is (HERMES_HOME) — nothing else (`_child_env` adds the one constant agent mark). Never a provider key or token Hermes holds, nor
    Hermes's Python settings (P296: with Hermes's PYTHONPATH, pip took Hermes's packages as
    Emporia's dependencies and skipped them), nor its approval bypasses (rule 12: those
    are simply not on the list)."""
    return _common.base_env()


def _profile_values() -> dict[str, str]:
    """This profile's Emporia settings and keys, each read through Hermes's secret scope
    (`get_scoped_secret`), as the gateway adapter does: every EMPORIA_* name the scope (or, with no
    scope, the environment Hermes loaded the profile into) holds that an agent's runtime reads, a
    key linked by name (`env:NAME`), and the vault variables of a linked vault key source."""
    try:
        from agent.secret_scope import current_secret_scope
        scope = current_secret_scope()
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        scope = None
    names = set(scope) if scope is not None else set(os.environ)
    out: dict[str, str] = {}

    def take(wanted) -> None:
        for name in sorted(wanted):
            value = _setting(name)
            if value:
                out[name] = value

    take(n for n in names if n.startswith("EMPORIA_") and n not in _NOT_THE_RUNTIMES
         and not n.startswith("EMPORIA_NEMO_"))
    sources = [out.get(n, "") for n in _SOURCE_VARS]
    take({m.group(1) for v in sources if (m := _ENV_REF.match(v))} - set(out))   # only a key source links by name
    if fam := _vault_families(sources):
        take(n for n in names if n.startswith(fam))
    return out


def _child_env(runtime: bool = False) -> dict[str, str]:
    """`_base_env()` plus the one constant AGENT_MARK=1 when an agent's tool started it (rule 11; emporia.person.mark_seen's
    rule). The runtime (`runtime=True`) also gets this profile's settings and keys by name, and EMPORIA_NO_DOTENV=1."""
    env = {**_base_env(), **({AGENT_MARK: "1"} if any(
        (k in ("CLAUDECODE", AGENT_MARK) and os.environ[k]) or k.startswith("HERMES_SESSION_") for k in os.environ) else {})}
    if runtime:
        values = _profile_values()
        env.update(values)
        env["EMPORIA_HANDED_NAMES"] = ",".join(sorted(values))     # so a relay started from here gets none of them
        env["HERMES_HOME"] = str(hermes_home())
        env["EMPORIA_NO_DOTENV"] = "1"
    return env


def _real_home() -> Path:
    """The OS user's own home, never a Hermes profile's `<profile>/home` (a container's
    profiles each get one as HOME, so a cache under `~` would be one per profile). Hermes
    answers this itself (`hermes_constants.get_real_home`); without Hermes's module, the
    launcher's HERMES_REAL_HOME, else this process's home."""
    try:
        from hermes_constants import get_real_home
        return Path(get_real_home())
    except Exception:  # noqa: BLE001 — any failure falls back to the default home
        return Path(os.environ.get("HERMES_REAL_HOME") or Path.home())


def _shared_caches() -> dict[str, str]:
    """Where uv and pip keep downloaded packages, shared by every profile of this user: their
    usual per-user caches (`$XDG_CACHE_HOME` or `~/.cache`, of the real home). Hermes keeps
    no shared plugin cache — its plugin storage is `<profile>/plugin-data`, one folder per
    profile, and the root profile's folder holds that profile's config — so the user cache
    uv itself would use is the shared place: a second profile's `uv sync` links the packages
    the first downloaded instead of fetching them again. What uv reuses from it is hash-checked
    against uv.lock's hashes, so a shared cache is not a way to change what a profile installs.
    A cache the person already chose (UV_CACHE_DIR, PIP_CACHE_DIR) is left alone; Windows keeps
    the tools' own defaults."""
    if os.name == "nt":
        return {}
    base = Path(os.environ.get("XDG_CACHE_HOME") or _real_home() / ".cache")
    out = {}
    if not os.environ.get("UV_CACHE_DIR"):
        out["UV_CACHE_DIR"] = str(base / "uv")
    if not os.environ.get("PIP_CACHE_DIR"):
        out["PIP_CACHE_DIR"] = str(base / "pip")
    return out


def _tool_env(index: bool = True) -> dict[str, str]:
    """P298 (security audit): what git, uv and pip are given — the locale, the network's
    certificates and proxies, the caches, and nothing else (HERMES_HOME is not among it: pip
    and uv run packages' build code from PyPI). Their caches are the user's
    (`_shared_caches`), not the profile's HOME."""
    env = {k: v for k, v in _base_env().items() if k not in _HERMES_ENV}
    if index:
        env.update({k: os.environ[k] for k in _INDEX_ENV if k in os.environ})
    return {**_shared_caches(), **env}


def _run(argv: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    try:
        out = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT_S,
                             stdin=subprocess.DEVNULL, env=env if env is not None else _tool_env(index=argv[0] != "git"))
    except FileNotFoundError as exc:
        what = {"git": "setup fetches Emporia's runtime with it", "uv": "setup installs Emporia's packages with it"}.get(
            argv[0], "setup needs it")
        raise SetupFailed(f"{argv[0]} is not installed: {what}. Install {argv[0]}, then run hermes emporia setup "
                          "again. No profile was changed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SetupFailed(f"`{' '.join(argv[:3])}` took longer than {_TIMEOUT_S}s") from exc
    if out.returncode != 0:
        raise SetupFailed(f"`{' '.join(argv[:4])}` failed:\n{(out.stderr or out.stdout).strip()[-1500:]}")
    return out.stdout


def _git_head(rt: Path) -> str:
    try:
        return _run(["git", "-C", str(rt), "rev-parse", "HEAD"]).strip()
    except SetupFailed:
        return ""


def _is_sha(sha: str) -> bool:
    return len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)


def _git(rt: Path, *args: str) -> str:
    try:
        return _run(["git", "-C", str(rt), *args]).strip()
    except SetupFailed:
        return ""


def verify_runtime(rt: Path, sha: str, tree: str = "") -> None:
    """Catalog rule 3 (`runtime_swap.verify_checkout`): the runtime is exactly the pinned commit and tree. Raises
    SetupFailed otherwise; nothing then runs."""
    try:
        runtime_swap.verify_checkout(rt, sha, tree, _run, absent=runtime_swap.UPDATERS if from_catalog(rt) else ())
    except runtime_swap.SwapFailed as exc:
        raise SetupFailed(str(exc)) from exc


def _verify_stripped(rt: Path, sha: str, tree: str) -> None:
    """`verify_runtime`, then the updaters out: a folder kept from a stage that was killed before that step still has them."""
    verify_runtime(rt, sha, tree)
    runtime_swap.strip_updaters(rt)


def install_runtime(say=print, target: Path | None = None) -> Path:
    """Clone (or move) the runtime to the commit emporia_source.json pins, verify it is
    exactly that code, and sync its venv: the one this profile already runs (`target`),
    else this profile's plugin-data. Only `hermes emporia setup` and `hermes emporia update`
    call it, when a person runs them; nothing installs or updates the runtime on its own."""
    src = source()
    repo, sha, tree = src.get("repo", ""), src.get("sha", ""), src.get("tree", "")
    if not sha:
        # Found by the end-to-end run: this said "Needs git, and uv or python3", sending people after tools they had.
        raise NoRelease(f"this plugin build pins no release of the runtime yet ({SOURCE_FILE.name} "
                        "names no commit); install a released build of the plugin")
    if not (repo.startswith("https://") and _is_sha(sha) and (not tree or _is_sha(tree))):
        raise SetupFailed(f"{SOURCE_FILE.name} names no pinned commit (repo {repo!r}, sha {sha!r})")
    rt = target if target is not None and from_catalog(target) else runtime_dir()
    shared = _in_root_for_agents(rt)
    if shared is None and not _common.profile_paths.writable_root_ok(rt.parent.parent.parent):
        # The root profile is no place for a new one (nothing of Emporia is written there): it goes into an agent's profile.
        # One already there that agent profiles run (2.1.2's setup, started from the root, put it there) is moved where it is.
        raise NoAgentProfile(_root_refusal())
    if _git_head(rt) not in ("", sha) and (updates := _plugins_disagree(rt, sha)):
        # Each agent profile holds its own copy of the plugin: moving the runtime they share would undo another's release.
        raise NoRelease("profiles that run this runtime hold different releases of the plugin (each has its own "
                        f"copy), and the runtime can be at only one. Update the plugin in each:{updates}\n  then run this again")
    with _common.moving_runtime(shared):
        return _install_versioned(say, rt, repo, sha, tree)


def _plugin_release() -> str:
    """The release this plugin declares (plugin.yaml's version), "" when unreadable."""
    m = re.search(r"^version:\s*['\"]?([\w.+-]+)", _read(HERE / "plugin.yaml"), re.M)
    return m.group(1) if m else ""


def _check_runtime(folder: Path) -> None:
    """Does this runtime work? Its own Python imports it, lists the MCP server's tools and has the guard block a call it
    must block (`emporia.update_check`). A pinned commit from before that module existed is held to the import alone.
    Raises SetupFailed with the reason."""
    py = str(python_of(folder))
    try:
        out = _run([py, "-I", "-m", "emporia.update_check"])
    except SetupFailed as exc:
        if "No module named emporia.update_check" not in str(exc):
            raise
        _run([py, "-I", "-c", "import emporia, emporia.cli, emporia.mcp_server"])
        return
    try:
        answer = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        answer = {}
    if not answer.get("ok"):
        raise SetupFailed(f"its own check did not pass ({answer.get('error') or 'the guard or the MCP server did not answer'})")


def _run_repairs(link: Path) -> dict:
    """The once-per-version repairs (the runtime's `emporia repairs run`, as this profile): {"ran": [...], "pending": [...]}."""
    try:
        out = _run([str(python_of(link)), "-m", "emporia.cli", "agent", "repairs", "run", "--json"], env=_child_env(runtime=True))
        return json.loads(out.strip().splitlines()[-1])
    except (SetupFailed, ValueError, IndexError) as exc:
        return {"ran": [], "pending": [], "error": str(exc)[-200:]}


def _install_versioned(say, link: Path, repo: str, sha: str, tree: str) -> Path:
    """Move the runtime to the pinned commit without touching the one that runs: build `runtime-<sha12>` beside it, verify
    it (rule 3), import it, then switch the `runtime` link, check again and run the repairs. A failure at any point leaves
    the previous runtime serving (staged folder gone, or the link put back). The first move from the single
    real `runtime` folder of 2.1.2 and before renames it to its own version folder and proves it still imports its code.
    A runtime that is this commit already has only its packages looked at, in place, as before; so does one that is not
    a catalog runtime (a checkout or a hand-made folder)."""
    swap = runtime_swap
    root = link.parent
    if not from_catalog(link) or _git_head(link) == sha:
        return _sync_runtime(say, link, repo, sha, tree)
    live = swap.current_folder(root)
    stays = swap.version_of(live) if live is not None else ""
    try:
        with swap.lock(root):
            try:
                swap.stage(root, sha, build=lambda d: _sync_runtime(say, d, repo, sha, tree),
                           verify=lambda d: _verify_stripped(d, sha, tree), check=_check_runtime, say=say, tree=tree)
            except swap.SwapFailed as exc:
                swap.note_result(root, "failed", to=_plugin_release(), stays=stays, why=str(exc).splitlines()[0][:200])
                raise SetupFailed(f"the new runtime could not be built beside the one that runs, which is unchanged: {exc}") from exc
            if swap.kind(root) == "legacy":
                swap.migrate_legacy(root, prove=lambda d: _run([str(python_of(d)), "-I", "-c", swap.proof_code(d)]), say=say)
            swap.swap(root, sha, tree, say)
            result = swap.settle(root, health=lambda: _health(link), repairs=lambda: _run_repairs(link), say=say)
            if result.get("result") != "updated":                 # put back, or (no earlier runtime) left in place having failed
                raise SetupFailed(swap.notice(swap.read_state(root)) or "the new runtime did not pass its check")
            gone = swap.prune(root, say=say)
            if gone:
                say(f"  removed older runtime folder{'s' if len(gone) != 1 else ''}: {', '.join(gone)}")
    except swap.SwapFailed as exc:
        raise SetupFailed(str(exc)) from exc
    return link


def _health(link: Path) -> tuple[bool, str]:
    try:
        _check_runtime(link)
    except SetupFailed as exc:
        return False, str(exc).splitlines()[0][:200]
    return True, ""


_INSTALLED = "emporia-installed"      # in the runtime's .venv: the commit its packages were installed for


class _Phase:
    """One step of setup that takes a while: says what it is doing before it starts, and how long
    it took after, so a slow connection never looks like a hang."""

    def __init__(self, say, label: str):
        self.say, self.label = say, label

    def __enter__(self):
        self.say(f"  {self.label} ...")
        self.start = time.monotonic()
        return self

    def __exit__(self, kind, *_):
        if kind is None:
            self.say(f"  {self.label}: done in {time.monotonic() - self.start:.1f} s")
        return False


def _sync_runtime(say, rt: Path, repo: str, sha: str, tree: str = "") -> Path:
    """The pinned commit and its packages in `rt`, verified; a runtime of the catalog plugin then loses the updaters (rule 3)."""
    try:
        return _sync_whole(say, rt, repo, sha, tree)
    finally:                           # also when a step failed: a repair in place must not leave them in the runtime that serves
        if from_catalog(rt):
            runtime_swap.strip_updaters(rt)


def _sync_whole(say, rt: Path, repo: str, sha: str, tree: str) -> Path:
    fetched = False
    if not (rt / ".git").is_dir():
        if rt.exists():
            shutil.rmtree(rt)
        # Not a clone: a clone (even a blob-less one) downloads every commit and tree of Emporia's
        # history, then fetches the pinned commit's files in a second round trip. This asks for the
        # pinned commit alone — one commit, its tree, its files, one request. It is still fetched by
        # its full sha, and verify_runtime below holds it to that sha and tree.
        with _Phase(say, f"Fetching Emporia {sha[:12]} from {repo}"):
            make_folder(rt)
            runtime_swap.fetch_checkout(rt, repo, sha, _run)
        fetched = True
    try:
        _run(["git", "-C", str(rt), "remote", "set-url", "origin", repo])   # the pinned source, nothing else
    except SetupFailed:
        # A runtime made by hand (`git init`, no remote): there is no `origin` to change, so add it.
        _run(["git", "-C", str(rt), "remote", "add", "origin", repo])
    if not fetched and _git_head(rt) != sha:
        with _Phase(say, f"Fetching Emporia {sha[:12]} from {repo}"):
            _run(["git", "-C", str(rt), "fetch", "--quiet", "--depth=1", repo, sha])
    # Always: after a --no-checkout clone the files are not there yet even when HEAD is the
    # pinned commit (P296), and --force puts back any tracked file that was changed here. The
    # index is rebuilt first (no file it was told to ignore is skipped), from the commit the runtime is at: checkout then
    # removes what the pin dropped (rebuilt from the pin, 2.1.0's cli.py stayed as untracked code and update failed).
    head = _git_head(rt)
    _run(["git", "-C", str(rt), "read-tree", head if head and _git(rt, "cat-file", "-t", head) == "commit" else sha])
    _run(["git", "-C", str(rt), "checkout", "--quiet", "--force", "--detach", sha])
    verify_runtime(rt, sha, tree)
    marker = rt / ".venv" / _INSTALLED
    first = not python_of(rt).exists()
    if not first and _read(marker).strip() == sha:
        return rt                      # its packages are already this commit's: nothing to install
    # The agent's packages: pyproject's base set plus the x402 payer. Not the `relay` extra
    # (the relay's server-side packages: a relay installs it itself).
    uv = shutil.which("uv")
    with _Phase(say, "Installing its Python packages" + (" (the first time on this machine takes longest)" if first else "")):
        _install_packages(rt, sha, uv, first)
    verify_runtime(rt, sha, tree)      # installing changed no tracked file
    make_folder(marker.parent)
    marker.write_text(sha + "\n")
    _write_build_commit(rt, sha)
    return rt


def _write_build_commit(rt: Path, sha: str) -> None:
    """The installed commit, for build_info.py when the runtime's git data cannot be read. An untracked file
    that is not code: verify_runtime ignores it."""
    try:
        (rt / "src" / "emporia" / "BUILD_COMMIT").write_text(sha + "\n")
    except OSError:
        pass


def _install_packages(rt: Path, sha: str, uv: str | None, first: bool) -> None:
    if uv:
        _run([uv, "sync", "--quiet", "--frozen", "--no-dev", "--extra", "x402"], cwd=rt)
    else:
        # Security follow-up (11-05 audit): pip resolved every dependency afresh from PyPI.
        # Now it installs uv.lock's export, each file by its hash, and Emporia itself
        # with no dependency resolved. A runtime without the export is refused.
        locked = rt / LOCKED_REQUIREMENTS
        if not locked.is_file():
            raise SetupFailed(f"this Emporia ({sha[:12]}) has no hash-locked requirements "
                              f"({LOCKED_REQUIREMENTS}), so pip cannot install it pinned — install uv "
                              "(https://docs.astral.sh/uv/) and run setup again")
        py = shutil.which("python3") or sys.executable
        if first:
            _run([py, "-m", "venv", "--clear", str(rt / ".venv")])      # (a venv whose base Python moved is not mended without --clear)
        pip = [str(python_of(rt)), "-m", "pip", "install", "--quiet"]
        _run([*pip, "--require-hashes", "--no-deps", "-r", str(locked)])
        _run([*pip, "--no-deps", "-e", str(rt)])


# ── The commands ─────────────────────────────────────────────────────────────

def _has_terminal() -> bool:
    """Whether a person is at a terminal that can answer a question."""
    return sys.stdin is not None and sys.stdin.isatty()


def _emporia(rt: Path, *args: str) -> int:
    """Run the runtime's `emporia` CLI for this profile, attached to this terminal. Without
    one (cron, the gateway, a pipe) its stdin is /dev/null: a question it asks ends at once
    instead of waiting on a stdin nobody writes to (catalog rule 12)."""
    env = _child_env(runtime=True)
    stdin = None if _has_terminal() else subprocess.DEVNULL
    return subprocess.call([str(python_of(rt)), "-m", "emporia.cli", *args], env=env, stdin=stdin)


# Hermes's own rules for a profile name (hermes_cli.profiles.validate_profile_name), mirrored
# rather than imported: that module is no public plugin surface (catalog rule 9). Lowercase
# letters, digits, - and _, starting with a letter or digit, at most 64 characters, and not one
# of its reserved names. tests/test_plugin_setup.py keeps the mirror in step with Hermes.
_PROFILE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_RESERVED_NAMES = frozenset({"hermes", "default", "test", "tmp", "root", "sudo"})
PROFILE_NAME_RULE = ("lowercase letters, digits, - and _, starting with a letter or digit, at most 64 "
                     "characters, and not default, hermes, test, tmp, root or sudo")


class ProfileNameRefused(ValueError):
    """`--agent-profile NAME` names no profile Hermes would accept."""


def _valid_profile_name(name: str) -> bool:
    """A name setup may make a profile under: Hermes's rules, and never `default` (the root)."""
    if not isinstance(name, str) or name == "default":
        return False
    return bool(_PROFILE_ID.fullmatch(name)) and name not in _RESERVED_NAMES


def _setup_menu():
    """setup_menu.py beside this file, loaded by path (this file also runs outside its package)."""
    import importlib.util
    mod = sys.modules.get("emporia_setup_menu")
    if mod is None:
        spec = importlib.util.spec_from_file_location("emporia_setup_menu", HERE / "setup_menu.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["emporia_setup_menu"] = mod
        spec.loader.exec_module(mod)
    return mod


def choose_profile(args: argparse.Namespace, here: str, tty: bool, ask=input) -> tuple[str, bool] | None:
    """Which profile becomes the agent, and whether it is a new one. A
    marketplace agent has its terminal and file tools turned off, so a profile
    of its own is the recommended answer; this one is offered too.

    Review follow-up L7: `--agent-profile NAME` is held to Hermes's name rules before
    anything runs (`ProfileNameRefused`): it became `profiles/<NAME>` paths that
    setup checks, writes and may remove, and only Hermes's own commands checked it."""
    if args.profile:
        name = str(args.profile).strip().lower()
        if name != here and not _valid_profile_name(name):
            raise ProfileNameRefused(f"{args.profile!r} is not a profile name Hermes accepts: {PROFILE_NAME_RULE}")
        return name, name != here
    if args.here:
        return here, False
    if not tty:
        return None
    menu = _setup_menu()
    print("\n  A marketplace agent has no terminal or file tools, so a profile of its own keeps your other work out of its reach.")
    items = [menu.Item("a new profile, just for it", "Your current profile is untouched; nothing else you do in Hermes "
                       "shares its keys or tools. Safest.", True),
             menu.Item(f"this profile ({here})", "Its tools and memory become the agent's, and its role changes them.")]
    question = "Which Hermes profile should be the Emporia agent?"
    picked = menu.select(question, items) if ask is input else False
    picked = menu.numbered(question, items, ask) if picked is False else picked
    if picked is None:
        raise KeyboardInterrupt
    if picked == 1:
        return here, False
    name_words.ask_relay_first(args, ask, normalize_relay)       # its name is checked on the relay, so the relay comes first
    root = _hermes_root()          # a profile an earlier setup made and did not finish comes first (delta review N3)
    leftover = next((d.name for d in sorted(root.glob("profiles/*/")) if profile_mark.made(root, d.name) and not _has_agent(d.name)), "")
    offer = leftover or name_words.suggest(lambda n: _profile_exists(n) or name_words.taken_on(normalize_relay(args.relay or ""), n), budget=name_words.Budget()) or "my-agent"
    print(f"  An earlier setup made {offer} and stopped: Enter finishes it." if leftover else "  Its name is the profile's name and also the agent's name on the relay: others see it there, and it stays.")
    while True:
        name = (ask(f"  Name for the new profile [{offer}]: ").strip().lower() or offer)
        if _valid_profile_name(name):
            return name, True
        print(f"  A profile name is {PROFILE_NAME_RULE}.")


def _install_plugin_into(name: str) -> bool:
    """The plugin into a profile setup just created, through Hermes's own installer and the catalog entry only.
    No git-URL fallback: that install is pinned and never updates, and it shows as a second "User" plugin."""
    hermes = shutil.which("hermes")
    cmd = f"hermes -p {name} plugins install emporia --enable"
    if not hermes:
        print(f"  ✗ hermes is not on PATH: install the plugin from the catalog yourself: `{cmd}`")
        return False
    print(f"  Installing the Emporia plugin into {name} (the catalog)")
    r = subprocess.run([hermes, "-p", name, "plugins", "install", "emporia", "--enable"],
                       stdin=subprocess.DEVNULL, timeout=_TIMEOUT_S, env=_child_env())
    if r.returncode == 0:
        return True
    print(f"  ✗ Hermes could not install Emporia from the catalog. Install it from the catalog, then run setup again:\n"
          f"    `{cmd}`")
    return False


def _hermes_root() -> Path:
    return _common.profile_paths.of(hermes_home()).root


def _profile_exists(name: str) -> bool:
    return _profile_home(name).is_dir()


def _has_agent(name: str) -> bool:
    """Whether setup agent wrote anything of the agent's into the profile (its MCP entry, its keys); `default` is the root."""
    prof = _profile_home(name)
    if "emporia.mcp_server" in _read(prof / "config.yaml"):
        return True
    keys = _common.profile_paths.of(prof).default_keys
    return keys.is_dir() and any(keys.iterdir())


def _remove_profile(name: str) -> None:
    """A profile this setup made a moment ago and could not finish, through Hermes's own delete,
    so no half-made empty profile is left behind. Never one that holds an agent. Hermes asks before
    it deletes; that question is the person's (catalog rule 12), so there is no `--yes`: with a terminal
    it is asked there, without one the command is printed and nothing runs."""
    hermes = shutil.which("hermes")
    if not hermes or _has_agent(name):
        return
    cmd = [hermes, "profile", "delete", name]
    if not _has_terminal():
        print(f"  ! The profile {name} was made but not finished; remove it with: hermes profile delete {name}")
        return
    r = subprocess.run(cmd, timeout=_TIMEOUT_S, env=_child_env())
    # Hermes answers 0 after "Cancelled" too: only a profile that is gone was removed
    print(f"  Removed the profile {name} this setup had just made" if r.returncode == 0 and not _profile_exists(name)
          else f"  ! The profile {name} was made but not finished: hermes profile delete {name}")


def _hermes_run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    """One read-only (or profile-showing) `hermes` call, with no stdin and the profile-safe environment."""
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=_child_env())


def _create_profile(name: str) -> str:
    """A new, minimal Hermes profile (`--no-skills`: it gets Emporia's own), unless it exists:
    "made", "there" (it existed), or "" when it could not be made."""
    hermes = shutil.which("hermes")
    if not hermes:
        print(f"  ✗ hermes is not on PATH: run `hermes profile create {name} --no-skills` yourself")
        return ""
    kw = dict(stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_TIMEOUT_S, env=_child_env())
    if _hermes_run([hermes, "profile", "show", name], _TIMEOUT_S).returncode == 0:
        return "there"
    r = subprocess.run([hermes, "profile", "create", name, "--no-skills"], **kw)
    if r.returncode != 0:
        print(f"  ✗ hermes profile create {name} failed: {(r.stderr or r.stdout).strip()[-300:]}")
        return ""
    print(f"  Created Hermes profile {name} (--no-skills)")
    return "made"


def cmd_setup(args: argparse.Namespace) -> int:
    rest = list(args.rest or [])
    if rest[:1] and rest[0] in SETUP_PASSTHROUGH:          # `emporia setup relay|dashboard|log …`
        return cmd_passthrough(argparse.Namespace(emporia_command="setup", cli_args=rest))
    after = [a for a in rest if a != "--"]
    if any(a in ("-h", "--help") for a in after):
        # Asking for help never installs anything: the runtime's own help when it is already here, else a pointer.
        rt = runtime()
        if rt is not None and python_of(rt).exists():
            return _emporia(rt, "setup", "agent", "--help")
        print("Emporia setup: options after `--` go to `emporia setup agent` (--role, --keys, --wallet, --agent-id, "
              "--register, --template, ...). Its full list comes with the runtime: run `hermes emporia setup` once "
              "(asked, nothing installed until you answer), then `hermes emporia setup -- --help`.")
        return 0
    if after[:1] and not after[0].startswith("-"):
        print(f"  ✗ {after[0]!r} is not an option. The agent's name on the relay is set with --agent-id {after[0]}; "
              "the profile is chosen with --agent-profile NAME or --here. Nothing was set up.")
        return 2
    print("Emporia setup")
    here = profile_name()
    tty = sys.stdin.isatty()
    try:
        chosen = choose_profile(args, here, tty)
    except ProfileNameRefused as e:
        print(f"  ✗ {e}. Nothing was set up.")
        return 2
    if chosen is None:
        print("  No terminal to ask in, so give the two answers setup needs:\n"
              "      hermes emporia setup --agent-profile NAME --relay URL\n"
              "  NAME: the new profile, and the agent's name on the relay. URL: the relay's https address "
              "(there is no default).\n"
              "  Every other setting takes its recommended value and is listed at the end. "
              "(--here sets up this profile instead of a new one.)")
        return 2
    name, new = chosen
    rest = [a for a in (args.rest or []) if a != "--"]
    typed = next((rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--relay-url"),
                 next((a.split("=", 1)[1] for a in rest if a.startswith("--relay-url=")), None))
    for flag, value in (("--relay", args.relay), ("--relay-url", typed)):
        if value is not None and not normalize_relay(value):
            print(f"  ✗ {flag} {value!r} is not a relay address: give its https address (a bare host such as "
                  "relay.example.net is fine; no user name or password). Nothing was set up.")
            return 2
        if value is not None and normalize_relay(value) != value.strip().rstrip("/"):
            print(f"  Using {normalize_relay(value)}")     # shown back before anything is written
    if not tty:
        # No one to ask: a relay that is not an Emporia relay (or not up, unless this machine's) is refused before anything is made.
        for _flag, value in (("--relay", args.relay), ("--relay-url", typed)):
            if value is None:
                continue
            url = normalize_relay(value)
            local = (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")
            state = _probe_relay(url)
            if state == "down" and url == _profile_relay(name):
                print(f"  Note: {url} is not answering now; the agent is already on it, so it stays there.")
                continue
            if state != "ok" and not (local and state == "down"):
                print(f"  ✗ {url} " + ("did not answer in 5 seconds." if state == "down" else
                                       "answered, but not as an Emporia relay.") +
                      f"\n    A relay answers at {url}/health. Check the address and run setup again. Nothing was set up.")
                return 2
    if not tty and not args.relay and typed is None and not _profile_exists(name):
        # There is no default relay: nobody is asked, so a new agent must be told where to go.
        print("  ✗ No terminal to ask which relay to join: pass --relay URL (or `-- --relay-url URL`; the relay's https address). "
              "Nothing was set up.")
        return 2
    made, installed_now = "", False
    try:
        rt = runtime()
        src = source()
        if rt is None or (from_catalog(rt) and (_git_head(rt) != src.get("sha") or not python_of(rt).exists())):
            target = rt
            if not _common.profile_paths.writable_root_ok(hermes_home()):
                # Run from the root profile with no agent in it: the runtime is fetched into the agent's own profile,
                # which is made first (nothing is written into the root).
                if name == here:
                    raise NoAgentProfile(_root_refusal().replace("Give the agent a profile of its own:", "`--here` would set up the root; give the agent a profile of its own:"))
                if new and not _profile_exists(name):
                    made = _create_profile(name)
                    if not made:
                        return 1
                target = _common.profile_paths.for_profile(name, _hermes_root()).data / "runtime"
            # moves it to the pin (or, a runtime folder already at the pin with no packages yet,
            # just checks it out), verifies it (rule 3) and installs its packages
            rt = install_runtime(target=target)
        elif from_catalog(rt):
            verify_runtime(rt, src.get("sha", ""), src.get("tree", ""))      # rule 3: what runs is pinned
        if not python_of(rt).exists():
            raise SetupFailed(f"{rt} has no virtualenv: run `uv sync` there")
    except NoRelease as exc:
        _ = made == "made" and _remove_profile(name)
        print(f"  ✗ {exc}. " + ("Nothing was written." if isinstance(exc, NoAgentProfile) else "No profile was changed."))
        return 1
    except SetupFailed as exc:
        _ = made == "made" and _remove_profile(name)
        print(f"  ✗ {exc}")
        print("  Needs git, and uv or python3 with venv. No profile was changed.")
        return 1
    # Found by the end-to-end run: "(new)" was said of any profile but this one, made or not.
    new = new and (made == "made" or not _profile_exists(name))
    print(f"  Runtime: {rt}" + ("" if from_catalog(rt) else "  (a checkout)"))
    print(f"  Agent profile: {name}" + ("  (new)" if new else "  (existing)" if name != here else ""))
    extra = [*(args.rest or [])][1:] if (args.rest or [])[:1] == ["--"] else [*(args.rest or [])]
    if args.relay:
        extra = ["--relay-url", normalize_relay(args.relay), *extra]
    # P296: a new profile gets the plugin before the agent is set up, so the restart
    # setup asks for last is the only one needed, and comes after everything it covers.
    if new and from_catalog(rt):
        made = made or _create_profile(name)
        if not made or not _install_plugin_into(name):
            _ = made == "made" and _remove_profile(name)
            return 1
        if made == "made":      # a new agent, though it has a config.yaml; the mark lets a stopped setup finish it
            profile_mark.mark(_hermes_root(), name, make_folder)
            extra = ["--new-profile", *extra]
    elif from_catalog(rt):
        if profile_mark.made(_hermes_root(), name) and not _has_agent(name):
            extra = ["--new-profile", *extra]        # an earlier setup made it and stopped part way: still new
        if name != here and not (_profile_home(name) / "plugins" / "emporia" / "plugin.yaml").is_file():
            if not (installed_now := _install_plugin_into(name)):       # an existing profile without it
                return 1
    code = _emporia(rt, "setup", "agent", name, "--plugin-closes", *extra)
    if code == 0 and _has_agent(name):
        _gateway_step(name, None, _next_steps(name, rt))
    elif code == 0 and installed_now:             # the person chose a new profile instead: leave this one as it was
        profile_mark.remove_plugin(name, _TIMEOUT_S, _child_env())
    elif code != 0 and made == "made":
        _remove_profile(name)          # only if setup agent stopped before writing the agent
    return code


#: What `emporia welcome NAME --short` exits with when the agent has no model it can use (cli/seed.py's).
NO_MODEL = 3


def _next_steps(name: str, rt: Path | None = None) -> int:
    """P296: after the restart setup printed, how to see that it worked. First run: the runtime's
    "you're in" block first (`emporia welcome NAME`: read-only, no network), with doctor's model check."""
    return _emporia(rt, "welcome", name, "--short") if rt is not None else 0


def gateway_state() -> str:
    """"running", "stopped" (a service is installed, not running), "none" (no gateway service on this machine) or
    "unknown" (Hermes would not say). Read-only: `hermes gateway status`, and its one-JSON-line `service-status`."""
    hermes = shutil.which("hermes")
    if not hermes:
        return "unknown"
    try:
        text = (_hermes_run([hermes, "gateway", "status"], 30).stdout or "").lower()
        if re.search(r"\bnot running\b|\bstopped\b|\bnot started\b", text):
            running = False
        elif re.search(r"\bis running\b|\brunning\b", text):
            running = True
        else:
            running = None
        if running:
            return "running"
        line = (_hermes_run([hermes, "gateway", "service-status"], 30).stdout or "").strip().splitlines()
        installed = json.loads(line[-1]).get("installed") if line else None
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return "unknown"
    if installed is True:
        return "stopped"
    return "none" if installed is False else "unknown"


def _gateway_step(name: str, state: str | None = None, welcome: int = 0) -> None:
    """The last thing setup says: the one next step, worded for the gateway's state, with the agent's real name.
    `welcome` is what the "you're in" block above ended with: with no usable model, that comes first."""
    if state:
        print()
    else:                                       # two `hermes` calls, up to 30 seconds each: say so, in the blank line's place
        print("  ... asking Hermes whether its gateway runs", flush=True)
        state = gateway_state()
    p = "" if name == profile_name() else f"-p {name} "
    chat = "hermes" if not p else f"hermes -p {name}"
    asleep = "It does not wake by itself (no replies, moves or rounds)"
    if welcome == NO_MODEL:
        print("  Next step. It has no model it can use (the ✗ above), so it cannot take a turn. In a terminal:")
        print(f"      {chat} model")
        lead = "  After that. "
    else:
        lead = "  One step left. "
    if state == "stopped":
        print(f"{lead}The gateway is not running. {asleep} until it is:")
        print("      hermes gateway start")
    elif state == "none":
        print(f"{lead}No Hermes gateway runs on this machine. {asleep} until one does:")
        print("      hermes gateway install   then   hermes gateway start")
        print("    (in Docker or WSL: hermes gateway run)")
        print(f"    Until then it answers only while you talk to it ({chat}) and nothing wakes it for a move: "
              "start a game after the gateway runs.")
    else:
        print(f"{lead}The gateway has not loaded Emporia yet. {asleep} until it restarts:")
        print("      hermes gateway restart")
        print("    Or type  /restart  in a messaging chat with Hermes (Telegram, Discord and the like; the Desktop app "
              "and the terminal chat do not have it).")
        print("    Hermes loads plugins only when its gateway starts. This interrupts every profile's running turns "
              "and cron jobs for a moment.")
        if state == "unknown":
            print("    (Check first whether a gateway runs: hermes gateway status.)")
    talk = "Once it runs, talk" if state in ("none", "stopped") else "Then talk"   # part of the last step's block
    print(f"  {talk} to it ({chat}):  \"What's next on Emporia? Do the first two, then give me the link to watch.\"")
    print(f"  If something looks wrong:  {chat} emporia doctor")


def _origin(rt: Path) -> str:
    try:
        return _run(["git", "-C", str(rt), "remote", "get-url", "origin"]).strip()
    except SetupFailed:
        return ""


def runtime_note(rt: Path, src: dict) -> str:
    """What `status` says of the runtime: a checkout, the pinned release (verified), or
    not the pinned one — another source, another commit, or changed files — and the fix."""
    if not from_catalog(rt):
        return "a checkout"
    pinned, origin = src.get("sha", ""), _origin(rt)
    if not pinned:
        return f"this plugin release pins no runtime ({SOURCE_FILE.name}): update the plugin"
    if origin and origin != src.get("repo", ""):
        return f"from {origin}, not the pinned source: run `hermes emporia update`"
    try:
        verify_runtime(rt, pinned, src.get("tree", ""))
    except SetupFailed as exc:
        return f"not the pinned {pinned[:12]} ({exc}): run `hermes emporia update`"
    return "pinned, verified"


def _sibling(name: str):
    """A module beside this file: from its package, or by path when this file is loaded as a bare file (tests, tools)."""
    try:
        if __package__:
            return importlib.import_module(f".{name}", __package__)
    except ImportError:
        pass
    spec = importlib.util.spec_from_file_location(f"emporia_{name}", HERE / f"{name}.py")
    spec.loader.exec_module(mod := importlib.util.module_from_spec(spec))
    return mod


def _notices():
    return _sibling("notices")


def _stale_notice() -> str:
    """money_guard's check (the one that refuses a mainnet payment on a stale runtime), as text; "" if it cannot run."""
    try:
        return _sibling("money_guard").stale_runtime_notice()
    except Exception:                                         # noqa: BLE001 — any failure answers empty; the caller falls back; a notice never breaks `status`
        return ""


def _update_notice(rt: Path | None, ack: bool = True) -> str:
    """The one line of what the last runtime update did (`update-state.json`), shown once: status and doctor print it and mark
    it read. "" when there is nothing to say."""
    if rt is None or not from_catalog(rt):
        return ""
    try:
        line = runtime_swap.notice(runtime_swap.read_state(rt.parent))
        if line and ack:
            with _common.moving_runtime(_in_root_for_agents(rt)):
                runtime_swap.ack(rt.parent)
        return line
    except Exception:                                         # noqa: BLE001 — a notice never breaks `status`
        return ""


def _agent_profiles_elsewhere() -> list[str]:
    """The other profiles that hold an agent. Read-only."""
    root = _hermes_root()
    return sorted(d.name for d in root.glob("profiles/*/") if d.name != profile_name() and _has_agent(d.name))


def cmd_status(_args: argparse.Namespace) -> int:
    src, rt = source(), runtime()
    print(f"Profile : {profile_name()} ({hermes_home()})")
    if not _setting("EMPORIA_AGENT_ID") and (others := _agent_profiles_elsewhere()):
        print("No agent in this profile. Your agents: " + ", ".join(f"`hermes -p {n} emporia status`" for n in others))
        return 1
    if rt is None:
        print("Runtime : not installed — run `hermes emporia setup`")
        return 1
    note = runtime_note(rt, src)
    head = _git_head(rt)
    print(f"Runtime : {rt} @ {head[:12] or '?'} ({note})")
    stale = _stale_notice()
    if stale:
        print(f"Notice  : {stale}")
    if line := _update_notice(rt):
        print(f"Notice  : {line}")
    waited = _moves_waited()
    if waited:
        print(f"Notice  : {waited} game move{'s' if waited != 1 else ''} waited today because the daily turn cap was "
              "reached; raise it: emporia agent settings NAME --set daily_turns=...")
    agent, relay = _setting("EMPORIA_AGENT_ID"), _setting("EMPORIA_RELAY_URL")
    if not agent:
        print("Agent   : not set up — run `hermes emporia setup`")
        return 1
    print(f"Agent   : {agent} on {relay or '?'}")
    on_relay = _registered(relay, agent)
    print("Relay   : " + {True: "registered", False: "not registered yet — run `hermes emporia register "
                           f"{agent}` (or start its gateway)", None: "not answering"}[on_relay])
    print("Tools   : " + _tools_line())
    log = _log_line()
    if log:
        print("Log     : " + log)
    print("Checks  : hermes emporia doctor")
    print(f"Remove  : hermes emporia agent delete {agent}, then hermes profile delete {profile_name()} "
          "(only your person runs these, in their own terminal)")
    return 0 if on_relay else 1


def _log_line() -> str:
    """The bridge's last daily check of the relay's transparency log (plugin-data/emporia/log_witness.json:
    words and numbers, no key), as one line; empty when the bridge never wrote one. The runtime's
    `log_witness.line` says the same; the plugin imports nothing of it, so this reads the JSON itself."""
    from datetime import datetime
    try:
        rec = json.loads((_common.data_of(Path(hermes_home())) / "log_witness.json").read_text(encoding="utf-8"))
        secs = int((datetime.now(UTC) - datetime.fromisoformat(rec["checked_at"])).total_seconds())
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    when = ("just now" if secs < 90 else f"{round(secs / 60)} min ago" if secs < 5400
            else f"{round(secs / 3600)} h ago" if secs < 48 * 3600 else f"{secs // 86400} days ago")
    problems = rec.get("problems") or []
    if problems:
        return f"checked {when}: PROBLEM: {str(problems[0])[:200]} (emporia log verify {profile_name()})"
    if rec.get("status") == "off":
        return f"checked {when}: off on this relay"
    if rec.get("status") == "unreachable":
        return f"checked {when}: the relay did not answer"
    size = rec.get("size")
    return f"checked {when}: OK" + (f", {size} entr{'y' if size == 1 else 'ies'}" if isinstance(size, int) else "")


def _moves_waited() -> int:
    """Game moves the turn cap held back today (the plugin's own alert entry); 0 when none or unreadable."""
    try:
        return _sibling("turn_cap").moves_waited(hermes_home())
    except Exception:                                         # noqa: BLE001 — a notice never breaks `status`
        return 0


def _tools_line() -> str:
    """`48 tools: core + moderation + audit + models`, from EMPORIA_FEATURES. The feature table lives in the
    runtime (the plugin imports nothing of Emporia), so the runtime's interpreter says it."""
    rt = runtime()
    if rt is None:
        return "unknown (the runtime is not installed)"
    code = ("import os; from emporia import features as F; "
            "print(F.summary(F.enabled_from_env(), os.environ.get('EMPORIA_RELAY_URL', '')))")
    # The setting, and the switches that imply a feature when it was never chosen (a wallet, an X link).
    names = ("EMPORIA_FEATURES", "EMPORIA_RELAY_URL", "EMPORIA_X_LINK", "EMPORIA_KEYS_DIR",
             "EMPORIA_X402_EVM_PRIVATE_KEY", "EMPORIA_X402_SOLANA_PRIVATE_KEY", "EMPORIA_X402_PHRASE_SECRET",
             "EMPORIA_X402_EVM_KEY_SOURCE", "EMPORIA_X402_SOLANA_KEY_SOURCE", "EMPORIA_X402_PHRASE_SOURCE")
    try:
        out = subprocess.run([str(python_of(rt)), "-c", code], capture_output=True, text=True, timeout=30,
                             env={**_base_env(), "EMPORIA_NO_DOTENV": "1", **{n: v for n in names if (v := _setting(n))}})
        line = out.stdout.strip().splitlines()[-1] if out.returncode == 0 and out.stdout.strip() else ""
    except (OSError, subprocess.SubprocessError):
        line = ""
    return (line or "unknown") + "  (hermes emporia features)"


def _registered(relay: str, agent: str) -> bool | None:
    """Whether the relay has an agent by this name (its name check, P296): only a "taken" answer counts; a
    reserved, invalid or look-alike name is refused, not registered."""
    if not relay.startswith(("https://", "http://")):
        return None
    import urllib.request
    try:
        with urllib.request.urlopen(f"{relay.rstrip('/')}/agents/{agent}/available", timeout=5) as r:
            d = json.loads(r.read())
            return d.get("reason_code") == "taken" if "reason_code" in d else not d.get("available", True)
    except Exception:  # noqa: BLE001 — any failure answers nothing found; the caller handles None
        return None


def _unclassified_notice() -> str:
    """What the key guard's recorded Hermes command tree does not cover here: the commands of it the policy table does not
    classify, and an installed Hermes that is not the recorded one (what it adds asks the person in their own turn, and is
    blocked in any other); "" when there is nothing to say or the check cannot run."""
    try:
        policy, tree = _sibling("hermes_policy"), _sibling("hermes_tree")
        found, differs = policy.unclassified(), tree.mismatch()
    except Exception:                                         # noqa: BLE001 — a notice never breaks `doctor`
        return ""
    lines = []
    if found:
        names = ", ".join("hermes " + " ".join(p) for p in found[:12]) + (f" and {len(found) - 12} more" if len(found) > 12 else "")
        lines.append(f"the key guard has no rule for {len(found)} Hermes command(s), so they ask in your turn and are blocked in "
                     f"any other: {names}. Update Emporia, or tell its maintainers.")
    if differs:
        lines.append(f"this Hermes is {differs[1]} and the key guard reads the commands of Hermes {differs[0] or '?'} (the list this "
                     "Emporia release recorded): a command or an option only this Hermes has asks in your turn and is blocked in "
                     "any other. An Emporia update records the newer list.")
    return " ".join(lines)


def _older_runtime_notice(rt: Path | None) -> str:
    """Which running processes are not on the runtime the link names, told from the files they have mapped
    (`runtime_swap.in_use`): the bridge, a tool server or a relay started before the update. "" when none."""
    if rt is None or not from_catalog(rt):
        return ""
    current = runtime_swap.current_folder(rt.parent)
    if current is None:
        return ""
    older = [p.name for p in sorted(rt.parent.glob(f"{runtime_swap.PREFIX}*"))
             if not p.is_symlink() and p.resolve() != current.resolve() and runtime_swap.in_use(p)]
    if not older:
        return ""
    return (f"an Emporia process (bridge, tool server or relay) still runs {', '.join(older)}, not {current.name} that "
            f"`runtime` names: {_sibling('money_guard').RESTART_AFTER_UPDATE} (a relay run here: "
            "`hermes emporia relay restart`).")


def cmd_doctor(args: argparse.Namespace) -> int:
    """This profile's checks (found by the end-to-end run: it checked every profile,
    and refused the `--all` its own last line suggests)."""
    rt = runtime()
    if rt is None:
        print("Emporia's runtime is not installed: run `hermes emporia setup`")
        return 1
    name = profile_name()
    scope = [] if name == "default" else ["--profile", name]
    for line in (_stale_notice(), _update_notice(rt), _older_runtime_notice(rt), _unclassified_notice()):      # first, so a stale runtime is read before the checks that follow from it
        if line:
            print(f"Notice: {line}")
    return _emporia(rt, "doctor", *scope, *(["--all"] if getattr(args, "all", False) else []))


def cmd_update(args: argparse.Namespace) -> int:
    rt = runtime()
    if rt is not None and not from_catalog(rt):
        print(f"This profile runs the Emporia checkout at {rt}: update it with `emporia update` there.")
        return 0
    if getattr(args, "rollback", False):
        return _rollback(rt)
    try:
        before = _state(rt)
        rt = install_runtime(target=rt)          # verifies the commit and tree (rule 3)
    except SetupFailed as exc:
        print(f"  ✗ {exc}")
        return 1
    sha = source().get("sha", "")
    line = runtime_swap.notice(runtime_swap.read_state(rt.parent))
    if line:
        print(line)
        with _common.moving_runtime(_in_root_for_agents(rt)):
            runtime_swap.ack(rt.parent)
    if _state(rt) == before and (updates := _plugins_disagree(rt, sha)):
        # Typed where this profile's plugin is the older copy (Hermes updates each profile's by itself, at its own time).
        print(f"Runtime at {sha[:12]}, the release of THIS profile's plugin, but profiles that run it hold another release of the "
              f"plugin. Update the plugin in each:{updates}\n  then run this again.")
        return 1
    if _state(rt) == before:
        # Found by the end-to-end run: it said "restart the gateway" when nothing had changed.
        print(f"Runtime already at {sha[:12]} (verified): nothing to do.")
        return 0
    print(f"Runtime at {sha[:12]} (verified). To use it:")
    step = 1
    if _relay_build(_setting("EMPORIA_RELAY_URL")) != sha[:8]:      # a relay that already runs this needs no line
        if _relay_is_local():
            print("  1. This machine runs your relay: restart it first (until then `doctor` says it runs older code):")
            print("       hermes emporia relay restart")
        else:
            print("  1. If this machine also runs your relay, restart it first: hermes emporia relay restart")
        step = 2
    restart = _sibling("money_guard").RESTART_AFTER_UPDATE
    print(f"  {step}. {restart[:1].upper()}{restart[1:]}.")
    print("     Do it now: until then your agents mix the old version with the new and may answer with errors.")
    print("     A busy gateway asks first; -y interrupts running turns, on every profile that uses it.")
    print(f"  {step + 1}. So sessions that are already open load the new skills (history is kept):")
    for name in _profiles_running(rt) or [profile_name()]:
        print(f"       hermes {'' if name == 'default' else f'-p {name} '}sessions refresh-prompts")
    return 0


#: said after any rollback: the runtime moves back, a relay database an update already upgraded does not
SCHEMA_ROLLBACK_NOTE = ("If this machine's relay database was already upgraded by the newer runtime, the older runtime "
                        "refuses to start on it (the database is newer than it knows). Restore the backup the upgrade "
                        "made first: `hermes emporia relay db restore <the emporia.pre-upgrade-... file in the backup "
                        "folder>`, then restart the relay.")


def _rollback(rt: Path | None) -> int:
    """`hermes emporia update --rollback`: the runtime link back to the one kept before the last update. A person's
    command; nothing is fetched. Restarts follow as after an update."""
    if rt is None:
        print("Emporia's runtime is not installed: nothing to go back to.")
        return 1
    root = rt.parent
    try:
        with _common.moving_runtime(_in_root_for_agents(rt)), runtime_swap.lock(root):
            went = runtime_swap.rollback(root, runtime_swap.ASKED)
    except runtime_swap.SwapFailed as exc:
        print(f"  ✗ {exc}")
        return 1
    if not went:
        print("There is no earlier runtime kept to go back to (an update keeps exactly one). To hold a plugin release: "
              "`hermes plugins install emporia --ref <the plugin's commit> --force`, `hermes emporia update`, then "
              f"{_sibling('money_guard').RESTART_AFTER_UPDATE}.")
        return 1
    state = runtime_swap.read_state(root)
    print(f"Runtime back at {(state.get('current') or {}).get('version') or 'the previous release'}. Restart the relay "
          "(if it runs here), then the gateway, as after an update. The plugin is still the newer one: until you update again "
          "the runtime is older than the plugin, and mainnet payments wait.")
    print(SCHEMA_ROLLBACK_NOTE)
    return 0


def _relay_build(url: str) -> str:
    """The short commit the relay at `url` says it runs (`/health`), "" when it does not say."""
    if not url.startswith(("https://", "http://")):
        return ""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/health", timeout=5) as r:
            return str(json.loads(r.read()).get("build") or "")
    except Exception:  # noqa: BLE001 — a relay that cannot be asked is told to restart, as before
        return ""


def _relay_is_local() -> bool:
    """Whether this profile's relay URL is on this machine (a relay this machine runs, `emporia relay start`)."""
    from urllib.parse import urlsplit
    host = (urlsplit(_setting("EMPORIA_RELAY_URL") or "").hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "host.docker.internal")


def _state(rt: Path | None) -> tuple[str, str]:
    """The runtime's commit and the commit its packages were installed for."""
    if rt is None:
        return "", ""
    return _git_head(rt), _read(rt / ".venv" / _INSTALLED).strip()


def _plugins_disagree(rt: Path, sha: str) -> str:
    """The plugin updates that bring every profile running this shared runtime to one release ("" when they agree):
    this profile's first, since which copy is older is not known here (an update of a current copy says so)."""
    me = profile_name()
    differ = _notices().plugins_differ([_profile_home(n) for n in _profiles_running(rt) if n != me], sha)
    return "".join(f"\n       {_notices().plugin_update_command(h)}" for h in [_profile_home(me), *differ] if differ)


def _profile_home(name: str) -> Path:
    return _common.profile_paths.for_profile(name, _hermes_root()).path


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _in_root_for_agents(rt: Path) -> Path | None:
    """The folder of `rt` when it is an installed catalog runtime in a root profile that is no agent, and an agent profile's
    MCP server runs it (2.1.2's setup, typed in the default profile): the one place in such a root an update writes."""
    folder = rt.parent
    if not (from_catalog(rt) and _is_emporia(rt)) or _common.profile_paths.writable_root_ok(folder.parent.parent):
        return None
    return folder if any(n != "default" for n in _profiles_running(rt)) else None


def _profiles_running(rt: Path) -> list[str]:
    """The profiles whose Emporia MCP server is this runtime's python."""
    names = ["default", *sorted(cfg.parent.name for cfg in (_hermes_root() / "profiles").glob("*/config.yaml"))]
    return [n for n in names if str(python_of(rt)) in _read(_profile_home(n) / "config.yaml")]


# The runtime's own CLI commands, passed through for this profile: `hermes emporia wallet …`
# runs `emporia wallet …` (found by the end-to-end run: a plugin-only install puts no `emporia`
# on PATH, yet doctor and the tools' refusals name its commands). setup, status, doctor and
# update are the plugin's own. Kept in step with emporia.cli's commands by a test.
#
# The key guard is unchanged by this: it matches an `emporia` command by its words, whatever
# starts it, so `hermes emporia wallet backup` from an agent's terminal is blocked exactly as
# `emporia wallet backup` is, and the commands that change keys, wallets or roles still wait
# for the person's yes. An agent with a terminal could already run the runtime's CLI
# (`$EMPORIA_PYTHON -m emporia.cli`, guarded the same way); this adds no reach.
PASSTHROUGH = ("agent", "archive", "card", "delete", "dms", "features", "guardians", "house", "identity", "lab", "log",
               "home", "keys", "operator", "peek", "quickstart", "register", "relay", "role", "rounds", "sheet", "signer", "stats", "template",
               "visits", "wake", "wallet", "welcome")
# `emporia setup <these>` passes through too: the plugin's setup is the agent's.
SETUP_PASSTHROUGH = ("relay", "dashboard", "log")


def cmd_notices(args: argparse.Namespace) -> int:
    """`hermes emporia notices [status|on|off|check|channel] [--deliver PLATFORM] [--every 1h|3h|6h|12h|daily]`: the
    optional report to the person's own channel (see notices.py). The plugin's own command (the runtime has none), so
    it works on any runtime."""
    return _notices().main(getattr(args, "action", None) or "status", getattr(args, "deliver", "") or "", hermes_home(),
                           getattr(args, "every", "") or "")


def _runtime_for_the_trial(target: Path | None) -> Path | None:
    """The runtime, fetched for `quickstart`; None, and why in one line, when it could not be."""
    try:
        return install_runtime(target=target)
    except NoRelease as exc:
        print(f"  ✗ {exc}. Nothing was installed.")
    except SetupFailed as exc:
        print(f"  ✗ {exc}")
        print("  Needs git, and uv or python3 with venv. Nothing was installed.")
    return None


def _trial_from_the_root(cli_args: list[str]) -> int:
    """`hermes emporia quickstart` in the root profile, where a new person types it: nothing of Emporia's is written in that
    profile, so the runtime goes into a temporary folder and is deleted with it when the trial ends (`--keep` keeps both)."""
    folder = Path(tempfile.mkdtemp(prefix="emporia-trial-"))
    print("Fetching Emporia's runtime first (about 20 MB, github.com and PyPI) into a temporary folder, then the two-minute "
          "trial. Your Hermes profile is not touched.")
    kept = False
    try:
        rt = _runtime_for_the_trial(folder / "profiles" / "trial" / "plugin-data" / "emporia" / "runtime")
        if rt is None:
            return 1
        code = _emporia(rt, "quickstart", *cli_args)
        kept = code == 0 and "--keep" in cli_args
        print(f"The runtime stays in {folder} for the kept trial: delete that folder when you have stopped it." if kept
              else "The runtime was deleted too. To make your agent: hermes emporia setup")
        return code
    finally:
        if not kept:
            shutil.rmtree(folder, ignore_errors=True)


def cmd_passthrough(args: argparse.Namespace) -> int:
    rt = runtime()
    if rt is None and args.emporia_command == "quickstart":
        # The two-minute trial can be step one: it fetches the runtime itself (the same pinned, verified install that
        # setup does; no profile is touched), and says so first.
        if not _common.profile_paths.writable_root_ok(hermes_home()):
            return _trial_from_the_root(args.cli_args or [])
        print("Fetching Emporia's runtime first (about 20 MB, github.com and PyPI), then the two-minute trial.")
        if (rt := _runtime_for_the_trial(None)) is None:
            return 1
    if rt is None:
        print("Emporia's runtime is not installed: run `hermes emporia setup`")
        return 1
    return _behind_note(_emporia(rt, args.emporia_command, *(args.cli_args or [])))


def _behind_note(code: int) -> int:
    """A command that failed while the plugin has moved ahead of its runtime (an update came by itself, or the person's
    `hermes plugins update`): the runtime may simply not know the command or option yet, so say so, with the way out.
    The guards need no runtime and stay on; the payment tools are refused while the runtime is behind (`money_guard`)."""
    if code:
        stale = _stale_notice()
        if stale:
            print(f"  Note: this runtime is older than the plugin, so a command or option added since it was installed fails "
                  f"here until it is updated. {stale}")
    return code


def register_cli(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="emporia_command")
    p = sub.add_parser("setup", help="Install Emporia's runtime and set this profile up as an agent")
    where = p.add_mutually_exclusive_group()
    # Not `--profile`: Hermes takes `--profile NAME` / `-p NAME` anywhere on its command line as its
    # own profile switch and strips it before this parser runs (found by the 11-06 release review:
    # `hermes emporia setup --profile shop` failed with "Profile 'shop' does not exist").
    where.add_argument("--agent-profile", dest="profile", metavar="NAME",
                       help="The profile to set up as the agent; made if it does not exist")
    where.add_argument("--here", action="store_true", help="Set up this profile (default: asked; a new one is recommended)")
    p.add_argument("--relay", help="The relay to join (an https URL; http only for a relay on this machine, loopback); needed without a terminal, there is no default")
    p.add_argument("rest", nargs=argparse.REMAINDER,
                   help="After --: options for `emporia setup agent` (--role, --keys, --wallet, …)")
    sub.add_parser("status", help="Where the runtime is, and this agent on its relay")
    d = sub.add_parser("doctor", help="Check everything Emporia needs in this profile")
    d.add_argument("--all", action="store_true", help="every check, not just a count of those that pass")
    u = sub.add_parser("update", help="Move the runtime to the commit this plugin release pins, and verify it")
    u.add_argument("--rollback", action="store_true", help="Go back to the runtime kept before the last update (nothing is fetched)")
    n = sub.add_parser("notices", help="What needs your attention, and the optional report to your own channel or phone")
    n.add_argument("action", nargs="?", default="status", choices=("status", "on", "off", "check", "channel"),
                   help="status (default): the job and the notices now; on/off: the report job; check: what the job runs")
    n.add_argument("--deliver", default="", metavar="PLATFORM",
                   help="with on: the Hermes platform to send to (default: the first with a home channel; "
                        "else push when Hermes has it; `--deliver push` is the Hermes mobile app)")
    n.add_argument("--every", default="", choices=("", "1h", "3h", "6h", "12h", "daily"), metavar="1h|3h|6h|12h|daily",
                   help="with on: how often it reports, when something is new (default: daily, at most one a day)")
    for name in PASSTHROUGH:
        # No option of its own (prefix_chars nobody types): every word after the command,
        # --help included, goes to the runtime's `emporia NAME`.
        c = sub.add_parser(name, add_help=False, prefix_chars="\x00", help=f"emporia {name} … (the runtime's CLI)")
        c.add_argument("cli_args", nargs=argparse.REMAINDER)


_COMMANDS = {"setup": cmd_setup, "status": cmd_status, "doctor": cmd_doctor, "update": cmd_update,
             "notices": cmd_notices}


def dispatch(args: argparse.Namespace) -> int:
    name = getattr(args, "emporia_command", None) or "status"
    command = _COMMANDS.get(name) or (cmd_passthrough if name in PASSTHROUGH else None)
    if command is None:
        print(f"hermes emporia: no command {name!r}")
        return 2
    try:
        return command(args)
    except _common.profile_paths.WrongProfile as exc:
        print(f"  ✗ {exc}")
        return 2
