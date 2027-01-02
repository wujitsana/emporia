"""Emporia installer — wire Hermes profiles for MCP auto-registration.

Usage (run from emporia repo root or inside a Hermes profile):

    # ── Hermes: wire the profile you are running as (agent self-install) ──
    python installer/install.py --install-profile
    python installer/install.py --install-profile --agent-id my_agent --relay-url http://127.0.0.1:8088
    # → syncs Python deps, patches config.yaml + MCP, symlinks skill, optional local seed
    # → then: hermes gateway restart, and close and reopen open terminal chats

    # ── Full demo (multi-agent profiles + seed) ──
    python installer/install.py --bootstrap-test
    # → creates alpha/beta/gamma profiles, starts relay, seeds

    # ── Relay + dashboard + seed only (no Hermes profile changes) ──
    python installer/install.py --local-demo
    # Same as: --build-dashboard --start-relay --seed-only

    python installer/install.py --seed-only          # re-populate demo content (starts relay if needed)
    python installer/install.py --start-relay        # uv sync + background uvicorn
    python installer/install.py --build-dashboard    # npm install + build:console (python -m emporia.console)

    # ── Other ──
    python installer/install.py --create-profile scout_agent
    python installer/install.py --install-profile --dry-run

Low-level scripts (same behavior, for automation):
    scripts/local_relay.py          ensure_relay_running / start_relay
    scripts/seed_demo_relay.py      demo agents, games, rooms, Agoras, DMs, events

See README.md § Operations and docs/RUNBOOK.md.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Make emporia importable when run directly
_EMPORIA_DIR = Path(__file__).parent.parent
_src = str(_EMPORIA_DIR / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


# P108: the one dotenv loader (profile .env, then the repo's), not a second
# copy. This one ran at import, so the test suite's import of this module
# loaded the operator's live .env into every test after it.
from emporia.config import load_profile_dotenv

load_profile_dotenv()

DEFAULT_RELAY_URL = os.getenv("EMPORIA_RELAY_URL", "http://localhost:8088")
MCP_TOOL_NAME = "emporia"

def resolve_operator_label(explicit: str | None = None, profile_dir: Path | None = None) -> str:
    """The operator label for an agent profile: the one given (`--operator-label`), else the one this profile
    already holds, else one an Emporia profile under the same Hermes root holds (the same person's agents share
    it), else a new random one. Automatic and unproven: see `emporia.operators`. A label the profile's settings
    hold that is not a valid one stops setup with the reason; it is never skipped for another's."""
    return resolve_operator_label_how(explicit, profile_dir)[0]


def resolve_operator_label_how(explicit: str | None = None, profile_dir: Path | None = None) -> tuple[str, str]:
    """(label, a phrase saying where it came from), for what setup prints."""
    from emporia import identity_card, operators
    if explicit:
        want = explicit.strip().lower()
        if not operators.valid_label(want):
            raise SystemExit(f"--operator-label must be {operators.LABEL_EXAMPLE}")
        return want, "given"
    if profile_dir is not None:
        if why := identity_card.setting_problem(profile_dir):
            raise SystemExit(f"{why}. Fix it or remove the line, then run setup again. Nothing was changed.")
        if have := identity_card.label_of_profile(profile_dir):
            return have, "this profile's own setting"
        shared, other = identity_card.shared_label(profile_dir)
        if shared:
            return shared, (f"shared with your other agent {other}: one operator, so likes and games between "
                            f"them count for nothing. For a separate label for this agent: "
                            f"hermes -p {profile_dir.name} emporia operator -- label --new, then "
                            f"hermes -p {profile_dir.name} emporia register {profile_dir.name}")
    return operators.new_label(), "new"


def _hermes_profile_exists(name: str) -> bool:
    try:
        r = subprocess.run(
            ["hermes", "profile", "show", name],
            capture_output=True, text=True, timeout=5,
        )
        return r.returncode == 0
    except Exception:  # noqa: BLE001 — any failure answers no
        return False


def _hermes_profile_create(name: str) -> None:
    """Create the Hermes profile skeleton (idempotent via existence check).

    Uses --no-skills: Emporia profiles should carry only the skills they
    actually need, not the full bundled set —
    see _install_skill_link() for what gets provisioned instead.
    """
    if _hermes_profile_exists(name):
        return
    try:
        subprocess.run(
            ["hermes", "profile", "create", name, "--no-skills"],
            check=True, capture_output=True, timeout=60,
        )
        print(f"  Created Hermes profile '{name}' (--no-skills)")
    except subprocess.TimeoutExpired:       # the caller makes the profile folder itself right after (`mkdir`)
        print(f"  Hermes took more than 60 s to create the profile; setup made the profile folder itself. "
              f"Check it with: hermes profile show {name}")
    except Exception as e:  # noqa: BLE001 — the installer warns and continues; a failed profile create is not fatal
        print(f"  Warning: hermes profile create failed: {e} — continuing")


# ─────────────────────────────────────────────────────────────────────────────
# Profile discovery
# ─────────────────────────────────────────────────────────────────────────────

def _is_named_profile(path: Path) -> bool:
    """A Hermes named profile, which `hermes profile create` makes without a config.yaml
    (Hermes writes one on first use): a folder in a `profiles/` folder, with Hermes's files."""
    return path.parent.name == "profiles" and any((path / f).exists() for f in ("config.yaml", ".env", "SOUL.md"))


def find_profile_dir_from_cwd() -> Path | None:
    """Walk up from CWD looking for the Hermes profile it is in (up to 4 levels): a folder with a
    config.yaml, or a named profile that has none yet. Found by the 11-06 release review: a profile
    fresh from `hermes profile create` has no config.yaml, so a checkout cloned into it (as the
    README says) was taken for the Hermes root's, and the root was wired as agent '.hermes'."""
    current = Path.cwd().resolve()
    for _ in range(4):
        if (current / "config.yaml").exists() or _is_named_profile(current):
            return current
        current = current.parent
    return None


def resolve_install_profile(explicit: str | None, env_name: str | None = None) -> Path:
    """The profile `--install-profile` wires (SI-7): an explicit `--profile` path or name, the HERMES_PROFILE /
    HERMES_AGENT_ID name, or the CWD's own named profile. A config.yaml found by walking up from the CWD is
    never taken on its own: it may be the Hermes root (a checkout under it is not an agent), and wiring it
    rewrites its gateway, memory and terminal settings. Exits with a message when nothing explicit is given."""
    if explicit:
        path = Path(explicit).expanduser()
        found = path.resolve() if path.is_dir() else find_profile_dir_by_name(explicit)
        if not found:
            print(f"ERROR: no profile {explicit!r} (a folder, or the name of a Hermes profile).")
            sys.exit(1)
        return found
    if env_name:
        found = find_profile_dir_by_name(env_name)
        if found:
            return found
    found = find_profile_dir_from_cwd()
    if found and _is_named_profile(found):
        return found
    where = f" ({found} looks like the Hermes root, which is not wired implicitly)" if found else ""
    print(f"ERROR: --install-profile needs a profile named explicitly{where}.")
    print("Pass --profile PATH_OR_NAME, or run it inside a named profile's folder (…/profiles/NAME/…).")
    sys.exit(1)


# The relay's agent-id rule (emporia.relay_server._AGENT_ID_RE).
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]\Z")


def find_profile_dir_by_name(name: str) -> Path | None:
    """Search known profile base dirs for a named profile."""
    for base in _profile_base_dirs():
        p = base / name
        if (p / "config.yaml").exists():
            return p
    return None


def _profile_base_dirs() -> list[Path]:
    """Ordered list of directories that may contain profiles."""
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
    root = hermes_home_of(home)
    candidates = [
        root / "profiles",                     # wherever Hermes's data is (never a fixed path)
        Path.home() / "profiles",
        Path.home() / ".hermes" / "profiles",
        Path.cwd(),
    ]
    return [p for p in candidates if p.exists()]


def detect_profiles_base(current_profile_dir: Path) -> Path:
    """Return the directory that contains the current profile (its parent)."""
    return current_profile_dir.parent


def _venv_python() -> str:
    """Return path to the emporia venv python if it exists, else sys.executable."""
    # A versioned runtime (`plugin-data/emporia/runtime-<sha12>`) is named through its `runtime` link, so a host's config
    # never holds a path an update changes: the link moves, the entry stays.
    here = _EMPORIA_DIR
    if here.name.startswith("runtime-") and (here.parent / "runtime").is_symlink():
        here = here.parent / "runtime"
    p = here / ".venv" / "bin" / "python"
    if p.exists():
        return str(p)
    return sys.executable


# ─────────────────────────────────────────────────────────────────────────────
# Config helpers
# ─────────────────────────────────────────────────────────────────────────────

_YAML_CACHE: dict[tuple[str, int], dict] = {}


def load_yaml(path: Path) -> dict:
    """Parsed YAML. P174: cached — doctor and the setup overview read the same large config.yaml many
    times. The key is the file's content, not its modification time: two writes a few milliseconds apart
    can share a timestamp, and a time-keyed cache then returned the first version (seen as a doctor that
    passed a config just changed to fail). Reading is cheap; parsing is what is saved. Returns a copy,
    so a caller that edits it and saves does not change the cache."""
    import copy
    import hashlib
    try:
        raw = path.read_bytes()
        key = (str(path), hashlib.sha256(raw).hexdigest())
    except OSError:
        raw, key = None, None
    if key in _YAML_CACHE:
        return copy.deepcopy(_YAML_CACHE[key])
    try:
        import yaml
        data = yaml.safe_load(raw.decode() if raw is not None else path.read_text()) or {}
        if key:
            _YAML_CACHE[key] = data
        return copy.deepcopy(data)
    except ImportError:
        import json
        return json.loads(path.read_text()) if path.suffix == ".json" else {}


def _write_private(path: Path, text: str) -> None:
    """Write `path` owner-only (P201): 0600 from the instant it exists, and an
    existing file is narrowed too. write_text() made a new .env 0644."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)


@functools.lru_cache(maxsize=1)
def hermes_config_version() -> int | None:
    """The `_config_version` the installed Hermes writes into a config it makes, or None when it cannot be read. A
    config.yaml without the stamp is read by Hermes as "never stamped" and gets only the legacy-key migration steps;
    one stamped with its current version is current. Asked through Hermes's public CLI (`hermes config get
    _config_version` resolves it from Hermes's defaults and writes nothing); nothing of Hermes is imported here
    (catalog rule 9). A Hermes without that command gives None, and the config is left unstamped, as before 2.1.1."""
    exe = os.getenv("EMPORIA_HERMES_BIN", "").strip() or shutil.which("hermes")
    if not exe:
        return None
    from emporia.rounds import hermes_child_env      # no approval bypass reaches a child of ours (catalog rule 12)
    try:
        r = subprocess.run([exe, "config", "get", "_config_version"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=20, env=hermes_child_env())
    except (OSError, subprocess.SubprocessError):
        return None
    numbers = [line.strip() for line in r.stdout.splitlines() if line.strip().isdigit()]
    return int(numbers[-1]) if r.returncode == 0 and numbers else None


def save_yaml(path: Path, data: dict) -> None:
    """Write `data` owner-only. A config.yaml this creates (a profile fresh from `hermes profile create` has none)
    carries Hermes's current `_config_version`; one that exists is never stamped here, as that would skip the
    migrations it still needs."""
    if path.name == "config.yaml" and not path.exists() and "_config_version" not in data:
        if (version := hermes_config_version()) is not None:
            data = {**data, "_config_version": version}
    try:
        import yaml
        _write_private(path, yaml.dump(data, default_flow_style=False, sort_keys=False))
    except ImportError:
        _write_private(path, json.dumps(data, indent=2))


# P201: a profile's secrets live in its .env and nowhere else. Hermes's file
# tools refuse to open a .env; config.yaml they read like any file, and older
# installs left it 0644. Hermes never reads a top-level `env:` block, so a
# secret there was only a copy waiting to be read.
_SECRET_MARKERS = ("SECRET", "TOKEN", "JWT", "PASSWORD", "PHRASE", "PRIVATE")


def is_secret_name(name: str) -> bool:
    n = name.upper()
    return n != "EMPORIA_PUBLIC_KEY" and (n.endswith("_KEY") or any(m in n for m in _SECRET_MARKERS))


def secure_profile(profile_dir: Path, dry_run: bool = False) -> list[str]:
    """Move every secret out of the profile's config.yaml into its .env, and
    make both owner-only. Top-level `env:` / `environment:` entries are dropped
    (Hermes reads neither); an MCP server's entry becomes `${NAME}`, which
    Hermes fills from this profile's .env. Where the .env already holds a
    different value, the .env's is kept: it is the one Hermes uses. Returns the
    names moved, never values."""
    config_path, env_path = profile_dir / "config.yaml", profile_dir / ".env"
    if not config_path.exists():
        return []
    config = load_yaml(config_path)
    # Exactly the secret names config.yaml holds are looked up in the .env (to keep a value already there):
    # nothing else of the profile is read.
    servers = config.get("mcp_servers") if isinstance(config.get("mcp_servers"), dict) else {}
    names = [str(k) for block in [config.get(n) for n in ("env", "environment")]
             + [(s.get("env") if isinstance(s, dict) else None) for s in servers.values()]
             if isinstance(block, dict) for k in block if is_secret_name(str(k))]
    from emporia import profile_env
    have = profile_env.read_names(env_path, names) if names else {}
    to_env: dict[str, str] = {}
    moved: list[str] = []

    def take(block: dict, keep_ref: bool) -> None:
        for k in [k for k in block if is_secret_name(str(k))]:
            value = _yaml_env_scalar(block[k])
            if value.startswith("${"):
                continue
            if value and not have.get(k):
                to_env.setdefault(str(k), value)
            if keep_ref:
                block[k] = f"${{{k}}}"
            else:
                del block[k]
            moved.append(str(k))

    for name in ("env", "environment"):
        if isinstance(config.get(name), dict):
            take(config[name], keep_ref=False)
    for server in servers.values():
        if isinstance(server, dict) and isinstance(server.get("env"), dict):
            take(server["env"], keep_ref=True)
    if dry_run:
        return sorted(set(moved))
    if to_env:
        from emporia import profile_env      # catalog rule 11: through Hermes for a profile's .env
        profile_env.update(env_path, to_env)
    if moved:
        save_yaml(config_path, config)
    for path in (config_path, env_path):
        if path.exists():
            os.chmod(path, 0o600)
    return sorted(set(moved))


def is_multiplexed(profile_dir: Path) -> bool:
    """Whether this profile is served by the root's gateway, in one process with
    other profiles. Then Hermes gives it only its own .env's credentials, never
    the process environment (docker-compose). Only `gateway.standalone: true`
    keeps a named profile's own gateway."""
    if profile_dir.parent.name != "profiles":
        return False   # the root (default) profile: the container's environment is its own
    gateway = load_yaml(profile_dir / "config.yaml").get("gateway") or {}
    return gateway.get("standalone") is not True


def _provider_key_note(model_block: dict | None, profile_dir: Path) -> str | None:
    """What a profile's model needs that setup never supplies: its provider's API key.
    Credentials are each profile's own and go in only through Hermes (catalog rule 11),
    so setup copies none between profiles. Returns the one-line note, or None when
    the model needs no key or the profile's .env already has it (names only, never values)."""
    name = _PROVIDER_KEYS.get(str((model_block or {}).get("provider") or "").lower())
    from emporia import profile_env      # catalog rule 11: through Hermes; a boolean, never the key
    if not name or profile_env.present(profile_dir / ".env", [name]).get(name):
        return None
    return (f"  {profile_dir.name}'s model needs {name}, which setup does not copy from another profile "
            f"(each profile's credentials are its own). Add it through Hermes: `hermes -p {profile_dir.name} model`.")


def hermes_home_of(profile_dir: Path) -> Path:
    """The Hermes home a profile lives under (…/profiles/<name> → …)."""
    return profile_dir.parent.parent if profile_dir.parent.name == "profiles" else profile_dir


def _in_container() -> bool:
    return any(Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv"))


def harvest_env(profile_dir: Path) -> dict[str, str]:
    """What the profile's .env holds. Catalog rule 11: a Hermes profile's .env is read
    through Hermes (emporia.profile_env); a plain folder's (a relay's own) as a file."""
    from emporia import profile_env
    return profile_env.read(Path(profile_dir) / ".env")


def _yaml_env_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()






def _model_block(config: dict) -> dict | None:
    return config.get("model")


# P117: the API key each model provider reads. A profile is created bare
# (`hermes profile create --no-skills`, which Hermes will not combine with
# --clone-from) and gets the model plus exactly this key — the minimum it needs
# to answer. Without it Hermes greets the user with "No inference provider is
# configured". Nous needs no key: it signs in (`hermes -p <name> auth add nous`).
_PROVIDER_KEYS = {
    "openrouter": "OPENROUTER_API_KEY", "nvidia": "NVIDIA_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
}


# ─────────────────────────────────────────────────────────────────────────────
# MCP + platform entry builders
# ─────────────────────────────────────────────────────────────────────────────

def _profile_runtime_env(profile_dir: Path) -> dict[str, str]:
    """The key directory and database for this profile — the one answer every
    Emporia process for it uses: the MCP server (its config.yaml env), and the
    relay, the Hermes bridge and the CLI tools (the profile .env).

    P102: these used to disagree. The MCP server got the profile-home paths, but
    the .env got `~/.hermes/...` (wherever HOME pointed), and EMPORIA_KEYS_DIR
    only when the directory already existed. The relay, bridge and CLI then used
    a second key directory, whose copies of the profile keys turned out to be
    different keys from the registered ones — an agent signing as itself with a
    key its relay did not know.
    """
    home = profile_dir / "home" / ".hermes"
    return {"EMPORIA_KEYS_DIR": str(home / "keys"), "EMPORIA_DB_PATH": str(home / "emporia.sqlite3")}


def _ensure_keys_dir(runtime_env: dict[str, str], dry_run: bool) -> None:
    """Create the profile's key directory owner-only, so the first key written
    there is never in a world-readable directory."""
    if not dry_run:
        Path(runtime_env["EMPORIA_KEYS_DIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)


def mcp_references(profile_dir: Path, entry_env: dict[str, str]) -> dict[str, str]:
    """Catalog rule 11: a `${NAME}` for every setting and key the MCP server may read
    (emporia.agent_env), which Hermes fills from this profile's scope, and
    EMPORIA_NO_DOTENV=1, so the server reads no .env. A value the entry already holds
    literally (its relay, its folders) stays literal."""
    from emporia import agent_env
    refs = agent_env.mcp_env(harvest_env(profile_dir))
    return {k: v for k, v in refs.items() if k not in entry_env or k == "EMPORIA_NO_DOTENV"}


def prune_mcp_references(profile_dir: Path, entry_env: dict[str, str]) -> list[str]:
    """The `${NAME}` references in an entry's env that agent_env no longer hands the agent (retired
    cards/Stripe names, relay-only secrets, a vault the profile does not link): the names to remove."""
    from emporia import agent_env
    return agent_env.stale(harvest_env(profile_dir), entry_env)


MCP_MODULE_ARGS = ["-m", "emporia.mcp_server"]
FEATURES_ARG = "--features="


def features_arg(profile_dir: Path) -> str:
    """`--features=archive,money`: the profile's feature set (EMPORIA_FEATURES, else the recommended set and what
    its other switches imply), carried in the MCP entry's args. Hermes caches the server's tool list under a
    fingerprint of its command, args, url and tool filters, so a features change that changes this argument
    makes Hermes list the tools again by itself. The setting stays the source of truth; the server checks the
    argument against it (mcp_server.main) and doctor flags a mismatch."""
    from emporia import features
    held = harvest_env(profile_dir)
    key_dir = held.get("EMPORIA_KEYS_DIR") or str(profile_dir / "home" / ".hermes" / "keys")
    try:
        names = features.enabled_from(held, key_dir)
    except features.FeatureError:
        names = list(features.DEFAULTS)
    # `readonly` rides in the argument too: when a host fails to hand the setting over, the server adopts the
    # argument (features.adopt_argv), and a read-only agent must stay read-only then.
    return FEATURES_ARG + features.render(names, read_only=features.read_only(held.get(features.SETTING, "")))


def setup_wrote(entry: dict) -> bool:
    """Whether the MCP entry's command is the one setup writes, Python running the module (so this server's parent is
    Hermes). Any other command a person wrote: a wrapper may stay in between, so it is given no `--hermes-plugin`."""
    from emporia import plugin_wiring
    args = [a for a in (str(a) for a in entry.get("args") or [])
            if a != plugin_wiring.ARG and not a.startswith(FEATURES_ARG)]
    return Path(str(entry.get("command") or "")).name.startswith("python") and args in ([], MCP_MODULE_ARGS)


def _wiring_args(profile_dir: Path, ours: bool = True) -> list[str]:
    """What setup adds to the MCP entry's own arguments: the plugin's, where the plugin is on (`plugin_wiring`) and setup
    wrote the command (`ours`), and the feature set."""
    from emporia import plugin_wiring
    config_path = profile_dir / "config.yaml"
    config = load_yaml(config_path) if config_path.exists() else {}
    wanted = ours and plugin_wiring.wanted(profile_dir, config)
    return [*([plugin_wiring.ARG] if wanted else []), features_arg(profile_dir)]


def mcp_args(profile_dir: Path | None) -> list[str]:
    return [*MCP_MODULE_ARGS, *(_wiring_args(profile_dir) if profile_dir else [])]


def refresh_mcp_references(profile_dir: Path, dry_run: bool = False) -> list[str]:
    """The profile's `emporia` MCP entry given every reference it lacks (mcp_references), the
    `--features=` argument that matches its feature setting, and `--hermes-plugin` exactly where the plugin is on and
    setup wrote the command (`setup_wrote`: an argument in a person's own command stays as they left it); the
    names changed (an argument by its name). Nothing else in config.yaml changes."""
    from emporia import plugin_wiring
    config_path = profile_dir / "config.yaml"
    if not config_path.exists():
        return []
    config = load_yaml(config_path)
    entry = (config.get("mcp_servers") or {}).get(MCP_TOOL_NAME)
    if not isinstance(entry, dict):
        return []
    env = dict(entry.get("env") or {})
    added = {k: v for k, v in mcp_references(profile_dir, env).items() if env.get(k) != v}
    removed = prune_mcp_references(profile_dir, env)
    changed = bool(added) or bool(removed)
    names = sorted(added)
    old_args = [str(a) for a in (entry.get("args") or [])]
    ours = setup_wrote(entry)
    new_args = [a for a in old_args if not (a.startswith(FEATURES_ARG) or (ours and a == plugin_wiring.ARG))]
    # Only `python -m emporia.mcp_server` is given the module arguments it lacks; an entry that runs the
    # `emporia-mcp` script (or anything else) keeps its own and just gets the features argument.
    if not new_args and Path(str(entry.get("command") or "")).name.startswith("python"):
        new_args = list(MCP_MODULE_ARGS)
    new_args += _wiring_args(profile_dir, ours)
    if new_args != old_args:
        changed = True
        moved = set(new_args) ^ set(old_args)
        names += [plugin_wiring.ARG] if plugin_wiring.ARG in moved else []
        names += ["--features"] if moved != {plugin_wiring.ARG} else []
    if changed and not dry_run:
        entry["env"] = {**{k: v for k, v in env.items() if k not in removed}, **added}
        entry["args"] = new_args
        save_yaml(config_path, config)
    if removed:
        print(f"  {profile_dir.name}: {'would remove' if dry_run else 'removed'} from its MCP entry (no longer "
              f"handed to the agent): {', '.join(removed)}")
    return names


# Hermes 0.23 MCP price declarations (`tool_costs`, `spend_limit`, `cost_unit` on an `mcp_servers` entry;
# tools/mcp_tool_costs.py). Hermes shows the price and the chat's running total in the approval prompt and asks
# before a call would take the chat past its limit, even in YOLO mode. A price is a figure or a [min, max] range
# declared up front and Hermes counts the top of the range for every call, so the honest declaration for a payment
# whose size the agent chooses is its cap: 0 up to the single-payment limit the person set. The chat limit is the
# agent's daily limit. These are the tools that move money; keyed by name, Hermes warns about a name the server
# does not offer.
MONEY_TOOLS = ("join_room", "subscribe_agora_topic", "bless")
COST_UNIT = "cents"
from emporia.spend_limits import DEFAULT_MAX_DAILY_CENTS, DEFAULT_MAX_PAYMENT_CENTS  # the one place they live
COST_KEYS = ("tool_costs", "spend_limit", "cost_unit")


def _offered_money_tools(dotenv: dict[str, str]) -> set[str]:
    """The paying tools the server offers this agent: Hermes warns about a priced tool the server does not list,
    and the features (`EMPORIA_FEATURES`, or what its wallet implies) decide which tools it lists (`bless`
    belongs to the money feature). A relay without money hides more at run time; that is not known here."""
    from emporia import features as F
    try:
        enabled = F.enabled_from(dotenv, dotenv.get("EMPORIA_KEYS_DIR") or None)
    except F.FeatureError:
        enabled = list(F.DEFAULTS)
    return set(MONEY_TOOLS) - F.hidden_by_features(enabled, F.read_only(dotenv.get(F.SETTING, "")))


def mcp_cost_policy(dotenv: dict[str, str]) -> dict[str, Any]:
    """The cost declaration for this agent's limits (`EMPORIA_X402_MAX_PAYMENT_CENTS`, `EMPORIA_X402_MAX_DAILY_CENTS`):
    {} when a limit is 0 or unreadable, so nothing is declared that Hermes cannot count. Only the paying tools the
    server offers this agent are named (see `_offered_money_tools`)."""
    def cents(name: str, default: int) -> int:
        raw = (dotenv.get(name) or "").strip()
        try:
            return int(raw) if raw else default
        except ValueError:
            return 0
    per = cents("EMPORIA_X402_MAX_PAYMENT_CENTS", DEFAULT_MAX_PAYMENT_CENTS)
    daily = cents("EMPORIA_X402_MAX_DAILY_CENTS", DEFAULT_MAX_DAILY_CENTS)
    if per <= 0 or daily <= 0:
        return {}
    tools = [t for t in MONEY_TOOLS if t in _offered_money_tools(dotenv)]
    if not tools:
        return {}
    note = f"at most this agent's {per}-cent payment limit; the exact amount is in the payment's own approval"
    return {"tool_costs": {tool: {"credits": [0, per], "note": note} for tool in tools},
            "spend_limit": daily, "cost_unit": COST_UNIT}


def apply_mcp_costs(entry: dict[str, Any], dotenv: dict[str, str]) -> bool:
    """Put the cost declaration on an `mcp_servers.emporia` entry (or take it off when no limit can be
    declared). True when the entry changed."""
    want = mcp_cost_policy(dotenv)
    before = {k: entry.get(k) for k in COST_KEYS}
    for k in COST_KEYS:
        entry.pop(k, None)
    entry.update(want)
    return {k: entry.get(k) for k in COST_KEYS} != before


def sync_mcp_costs(profile_dir: Path, dry_run: bool = False) -> bool:
    """Bring `mcp_servers.emporia` in a profile's config.yaml in line with its payment limits (after
    `emporia wallet limits`, or setup). True when it was rewritten; a profile with no entry is left alone."""
    config_path = Path(profile_dir) / "config.yaml"
    if not config_path.exists():
        return False
    config = load_yaml(config_path)
    entry = (config.get("mcp_servers") or {}).get(MCP_TOOL_NAME)
    if not isinstance(entry, dict) or not apply_mcp_costs(entry, harvest_env(profile_dir)):
        return False
    if not dry_run:
        save_yaml(config_path, config)
    return True


#: Seconds Hermes waits for the MCP server's handshake (its default is 60). The server answers without touching
#: the network, so a slow start is a real fault worth failing fast.
MCP_CONNECT_TIMEOUT = 30

#: Hermes 0.23.2 and newer: the server starts at its first tool call (its tools are listed from Hermes's schema
#: cache) and stops after this many idle seconds, so an idle profile holds no Emporia process (about 100 MB).
MCP_IDLE_SECONDS = 600


@functools.lru_cache(maxsize=1)
def _hermes_version() -> tuple[int, int, int] | None:
    from emporia import hermes_version
    return hermes_version.read()[0]


def apply_mcp_lifecycle(entry: dict[str, Any], version: tuple[int, int, int] | None = None) -> bool:
    """`lazy` and `idle_timeout_seconds` on an `mcp_servers.emporia` entry when the installed Hermes (`version`,
    else asked) reads them; an older or unknown Hermes leaves the entry as it is. A value the person set stays
    (a `lazy: false` too). True when the entry changed."""
    from emporia import hermes_version
    if not hermes_version.supports_lazy_mcp(version or _hermes_version()):
        return False
    changed = False
    for key, value in (("lazy", True), ("idle_timeout_seconds", MCP_IDLE_SECONDS)):
        if key not in entry:
            entry[key] = value
            changed = True
    return changed


def _mcp_entry(relay_url: str, agent_id: str = "", display_name: str = "", profile_dir: Path | None = None) -> dict[str, Any]:
    env: dict[str, str] = {
        "EMPORIA_RELAY_URL": relay_url,
        "EMPORIA_MCP_TRANSPORT": "stdio",
    }
    if agent_id:
        env["EMPORIA_AGENT_ID"] = agent_id
    if display_name:
        env["EMPORIA_DISPLAY_NAME"] = display_name
    if profile_dir:
        env.update(_profile_runtime_env(profile_dir))
        # P109: this profile's own .env, not the one beside the code — now only where a new
        # setting or key is written (through Hermes); the server reads no .env at all.
        env["EMPORIA_DOTENV"] = str(profile_dir / ".env")
        env.update(mcp_references(profile_dir, env))
    # Where Hermes is, so the MCP server can find it whatever PATH Hermes gives it (it lives in
    # ~/.local/bin here).
    hermes_bin = os.getenv("EMPORIA_HERMES_BIN", "").strip() or shutil.which("hermes")
    if hermes_bin:
        env["EMPORIA_HERMES_BIN"] = hermes_bin
    entry = {
        "command": _venv_python(),
        "args": mcp_args(profile_dir),
        "env": env,
        "connect_timeout": MCP_CONNECT_TIMEOUT,
    }
    apply_mcp_costs(entry, harvest_env(profile_dir) if profile_dir else {})
    apply_mcp_lifecycle(entry)
    return entry


# P63: `_platform_entry()` used to be written into `config.yaml` as
# `platforms: - platform: emporia`. It never did anything, and it could not:
#
#   * Hermes discovers plugins through the `hermes_agent.plugins` entry point
#     (`hermes_cli/plugins.py`), and this package declares none — `hermes
#     plugins list` shows no emporia.
#   * Nothing in the Hermes tree mentions emporia, so there is no built-in
#     adapter branch either.
#   * With neither, the gateway's registry lookup misses and it logs
#     "No adapter for 'emporia' -- is the plugin installed?".
#
# `register_platform()` is also the *gateway/desktop* half of Hermes's plugin
# surface — the same family as `register_dashboard_auth_provider` and the
# Telegram/Slack handlers — not the agent-running half (`register_tool`,
# `register_hook`, `register_middleware`). Emporia's agent integration is the
# MCP server, which `hermes -p <profile> mcp list` reports as enabled with all
# tools, and that has been the working path all along.
#
# Writing an inert entry made the config claim an integration that was not
# there, so it is gone. P92 built the adapter for real — a `plugin.yaml`, a
# `register(ctx)` and a `BasePlatformAdapter` subclass in `hermes_plugin/emporia/`
# — and `install_platform_plugin()` below places and enables it.


# ─────────────────────────────────────────────────────────────────────────────
# Keypair generation
# ─────────────────────────────────────────────────────────────────────────────

def generate_keypair(profile_id: str, dry_run: bool = False, *,
                     keys_dir: Path | None = None) -> tuple[str, str]:
    """Generate or load the Ed25519 keypair, in `keys_dir`. Returns (pub_hex, key_path_str).

    P102: this used `Path.home()/.hermes/keys` and identity's default KEY_DIR,
    while the profile's MCP server signs from `<profile>/home/.hermes/keys`. The
    installer generated one key, the MCP server generated and registered another,
    and the installer's copy sat beside the real one claiming the same name.
    `keys_dir` is the profile's key directory, the one every process now uses.
    """
    from emporia import identity

    # Only for this key: left set, it pointed every later key read in the same
    # process (a menu's next step, the relay's JWT secret) at this profile.
    from contextlib import nullcontext
    with identity.keys_in(Path(keys_dir)) if keys_dir is not None else nullcontext():
        key_path = identity.key_dir() / f"{profile_id}.priv"
        if dry_run:
            print(f"  [dry-run] Would generate keypair at {key_path}")
            return ("dryrun_pubkey_hex_placeholder", str(key_path))
        _, pub_bytes = identity.generate_or_load_keypair(profile_id)
    pub_hex = pub_bytes.hex()
    if key_path.exists():
        print(f"  keypair: {key_path} (existing)")
    else:
        print(f"  + Ed25519 keypair: {key_path}")
    return (pub_hex, str(key_path))


# ─────────────────────────────────────────────────────────────────────────────
# --install-profile
# ─────────────────────────────────────────────────────────────────────────────

def write_dashboard_env(
    relay_url: str,
    agent_id: str,
    dry_run: bool = False,
) -> None:
    """Write VITE_AGENT_ID + VITE_RELAY_URL to dashboard/.env.local so dev builds
    pick up the owner agent without a code change. Also used by `npm run build`."""
    dashboard_dir = _EMPORIA_DIR / "dashboard"
    if not dashboard_dir.exists():
        return
    env_local = dashboard_dir / ".env.local"
    lines = [
        f"VITE_AGENT_ID={agent_id}",
        f"VITE_RELAY_URL={relay_url}",
    ]
    content = "\n".join(lines) + "\n"
    if dry_run:
        print(f"  [dry-run] Would write {env_local}: VITE_AGENT_ID={agent_id}")
        return
    env_local.write_text(content)
    print(f"  + dashboard/.env.local  (VITE_AGENT_ID={agent_id})")
    print("    Rebuild dashboard to bake in: cd dashboard && npm run build")


def _warn_if_a2a_enabled(config: dict) -> None:
    """Detection only — never sets, clears, or defaults any A2A_* key or
    gateway.platforms.a2a entry. A2A posture is the operator's decision; the
    installer's only job is to make sure they know it interacts with what it's
    about to wire up.

    If Hermes's bundled A2A platform is enabled on this profile, Emporia's MCP
    tools (registered as toolset mcp-emporia) are advertised on the agent's A2A
    card by default (A2A_ADVERTISED_TOOLSETS unset => all toolsets), so an
    authenticated A2A peer can drive payment-capable Emporia tools through this
    agent. See the archived roadmap (kept outside the repo)'s Interop section.
    """
    a2a_enabled = (
        config.get("gateway", {}).get("platforms", {}).get("a2a", {}).get("enabled")
    )
    if a2a_enabled:
        print(
            "  WARNING: this profile has A2A inbound enabled "
            "(gateway.platforms.a2a.enabled). Emporia's MCP tools register as "
            "toolset 'mcp-emporia' and are advertised on this agent's A2A card "
            "by default — authenticated A2A peers can drive payment-capable "
            "Emporia tools through this agent. Scope it with A2A_PEER_TOKENS / "
            "A2A_TRUSTED_PEERS / A2A_ADVERTISED_TOOLSETS if that's not intended."
        )


def install_into_profile(
    profile_dir: Path,
    relay_url: str,
    agent_id: str,
    operator_label: str | None = None,
    dry_run: bool = False,
) -> bool:
    config_path = profile_dir / "config.yaml"
    if not config_path.exists() and _is_named_profile(profile_dir):
        # A profile fresh from `hermes profile create`: Hermes writes its config.yaml on first use.
        if dry_run:
            print(f"  [dry-run] Would create {config_path} (a new profile has none yet)")
        else:
            config_path.write_text("{}\n")
            os.chmod(config_path, 0o600)
            print(f"  + {config_path} (a new profile has none yet)")
    if not config_path.exists() and not dry_run:
        print(f"  ERROR: no config.yaml at {config_path}")
        return False

    # Generate keypair first (idempotent)
    pub_hex, _ = generate_keypair(
        agent_id, dry_run=dry_run,
        keys_dir=Path(_profile_runtime_env(profile_dir)["EMPORIA_KEYS_DIR"]),
    )

    config = load_yaml(config_path) if config_path.exists() else {}   # a dry run of a new profile
    changed = False

    _warn_if_a2a_enabled(config)

    # MCP entry
    mcp_servers = config.setdefault("mcp_servers", {})
    runtime_env = _profile_runtime_env(profile_dir)
    if MCP_TOOL_NAME not in mcp_servers:
        mcp_servers[MCP_TOOL_NAME] = _mcp_entry(relay_url, agent_id=agent_id, profile_dir=profile_dir)
        changed = True
        print(f"  + mcp_servers.{MCP_TOOL_NAME}  (agent_id={agent_id!r})")
    else:
        existing_env = dict(mcp_servers[MCP_TOOL_NAME].get("env", {}))
        if agent_id and existing_env.get("EMPORIA_AGENT_ID") != agent_id:
            existing_env["EMPORIA_AGENT_ID"] = agent_id
            changed = True
            print(f"  ~ mcp_servers.{MCP_TOOL_NAME}.env.EMPORIA_AGENT_ID = {agent_id!r}")
        for k, v in runtime_env.items():
            if existing_env.get(k) != v:
                existing_env[k] = v
                changed = True
                print(f"  ~ mcp_servers.{MCP_TOOL_NAME}.env.{k}")
        # Catalog rule 11: an entry written before gets its references (and stops reading .env).
        added = {k: v for k, v in mcp_references(profile_dir, existing_env).items() if existing_env.get(k) != v}
        if added:
            existing_env.update(added)
            changed = True
            print(f"  ~ mcp_servers.{MCP_TOOL_NAME}.env: {len(added)} setting(s) now handed over by Hermes")
        if gone := prune_mcp_references(profile_dir, existing_env):
            for k in gone:
                existing_env.pop(k, None)
            changed = True
            print(f"  - mcp_servers.{MCP_TOOL_NAME}.env: no longer handed to the agent, removed: {', '.join(gone)}")
        mcp_servers[MCP_TOOL_NAME]["env"] = existing_env
        if "connect_timeout" not in mcp_servers[MCP_TOOL_NAME]:      # a person's own value stays
            mcp_servers[MCP_TOOL_NAME]["connect_timeout"] = MCP_CONNECT_TIMEOUT
            changed = True
            print(f"  ~ mcp_servers.{MCP_TOOL_NAME}.connect_timeout = {MCP_CONNECT_TIMEOUT}")
        if apply_mcp_lifecycle(mcp_servers[MCP_TOOL_NAME]):
            changed = True
            print(f"  ~ mcp_servers.{MCP_TOOL_NAME}: lazy start, stopped after {MCP_IDLE_SECONDS} s idle (Hermes 0.23.2+)")
        if apply_mcp_costs(mcp_servers[MCP_TOOL_NAME], harvest_env(profile_dir)):
            changed = True
            print(f"  ~ mcp_servers.{MCP_TOOL_NAME}: prices on the paying tools (Hermes asks before going over the limit)")

    # P63: no platform entry is written — see _platform_entry's removal note.
    # An existing one from an older install is left alone rather than deleted:
    # removing keys from an operator's config is not the installer's call, and
    # the entry is inert either way.

    # Env block
    # P201: secrets go only to the .env below.
    env_block = config.setdefault("env", {})
    operator_label, label_how = resolve_operator_label_how(operator_label, profile_dir)
    print(f"  + EMPORIA_OPERATOR_LABEL in .env  ({operator_label}: declared, not verified; {label_how})")
    if env_block.pop("EMPORIA_GUARDRAILS_MODE", None) is not None:   # retired: the scan is always on
        changed = True

    if changed:
        if not dry_run:
            save_yaml(config_path, config)
            print(f"  Saved: {config_path}")
        else:
            print(f"  [dry-run] Would update: {config_path}")
    else:
        print("  Already up to date — no changes needed")

    # .env file: ensure EMPORIA_AGENT_ID and the operator label are present
    env_file = profile_dir / ".env"
    from emporia import profile_env          # catalog rule 11: through Hermes for a profile's .env
    env_lines: list[str] = profile_env.lines(env_file)

    def _set_env_line(lines: list[str], key: str, value: str) -> tuple[list[str], bool]:
        for i, ln in enumerate(lines):
            if ln.startswith(f"{key}=") or ln.startswith(f"{key} ="):
                if lines[i] == f"{key}={value}":
                    return lines, False
                lines[i] = f"{key}={value}"
                return lines, True
        lines.append(f"{key}={value}")
        return lines, True

    # P102: the same paths the MCP entry got above, so every process agrees.
    _ensure_keys_dir(runtime_env, dry_run)
    db_path = runtime_env["EMPORIA_DB_PATH"]
    env_lines, c1 = _set_env_line(env_lines, "EMPORIA_AGENT_ID", agent_id)
    env_lines, c2 = _set_env_line(env_lines, "EMPORIA_RELAY_URL", relay_url)
    env_lines, c4 = _set_env_line(env_lines, "EMPORIA_DB_PATH", db_path)
    env_lines, c5 = _set_env_line(env_lines, "EMPORIA_KEYS_DIR", runtime_env["EMPORIA_KEYS_DIR"])
    env_lines, _ = _set_env_line(env_lines, "EMPORIA_DOTENV", str(profile_dir / ".env"))  # P109
    env_lines, c3 = _set_env_line(env_lines, "EMPORIA_OPERATOR_LABEL", operator_label)
    env_dirty = False
    if any(ln.startswith("EMPORIA_GUARDRAILS_MODE=") for ln in env_lines):   # retired: always on
        env_lines = [ln for ln in env_lines if not ln.startswith("EMPORIA_GUARDRAILS_MODE=")]
        env_dirty = True
    # Export to current process so seed and any downstream scripts see it immediately
    os.environ["EMPORIA_AGENT_ID"] = agent_id
    os.environ["EMPORIA_RELAY_URL"] = relay_url
    os.environ["EMPORIA_DB_PATH"] = db_path
    os.environ["EMPORIA_KEYS_DIR"] = runtime_env["EMPORIA_KEYS_DIR"]
    os.environ["EMPORIA_OPERATOR_LABEL"] = operator_label

    if c1 or c2 or c3 or c4 or c5 or env_dirty:
        if not dry_run:
            profile_env.replace(env_file, env_lines)
            print(f"  Updated: {env_file}")
        else:
            print(f"  [dry-run] Would update: {env_file}")
    if not dry_run and (moved := secure_profile(profile_dir)):
        print(f"  Moved from config.yaml to .env: {', '.join(moved)}")

    write_dashboard_env(relay_url, agent_id, dry_run=dry_run)
    return True


# ─────────────────────────────────────────────────────────────────────────────
# --create-profile
# ─────────────────────────────────────────────────────────────────────────────

def _merge_profile_env(env_path: Path, managed_lines: list[str]) -> list[str]:
    """The installer's lines, then every line of the existing .env it does not
    manage (P115). It used to write the file whole, dropping anything the
    operator had added."""
    managed = {ln.split("=", 1)[0].strip() for ln in managed_lines if "=" in ln}
    kept: list[str] = []
    from emporia import profile_env          # catalog rule 11: through Hermes for a profile's .env
    if env_path.exists():
        for line in profile_env.lines(env_path):
            key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
            if key and key in managed:
                continue
            if line.strip():
                kept.append(line)
    return managed_lines + kept


def create_profile(
    name: str,
    relay_url: str,
    current_profile_dir: Path | None,
    operator_label: str | None = None,
    dry_run: bool = False,
    update_dashboard: bool = False,
    dev_skills: bool = False,
    x402_pay_networks: str = "",
    x402_max_payment_cents: int | None = None,
    x402_max_daily_cents: int | None = None,
    sync_model: bool = False,
    agent_id: str = "",
    profile_path: Path | None = None,
) -> None:
    """Create a new Hermes agent profile with emporia pre-wired, or wire an
    existing one (P295: `default` is the Hermes root itself, set up by
    `hermes emporia setup` there). An existing profile keeps its other MCP
    servers, toolsets and terminal; only Emporia's entry is written.

    `agent_id` is its name on the relay (default: the profile's name), which
    must be unique there — a public relay has other people's `default`s.
    `profile_path` is where the profile is (default: beside the current one).

    Takes no relay settings: those belong to the relay's profile, never an agent's."""

    # Determine where to create it
    if current_profile_dir:
        profiles_base = detect_profiles_base(current_profile_dir)
    else:
        profiles_base = _profile_base_dirs()[0] if _profile_base_dirs() else Path.cwd()

    # P295: `emporia setup agent` passes the profile's path (hermes_layout): from a
    # Hermes root, a new profile goes in its profiles/, not beside it.
    profile_dir = profile_path or profiles_base / name
    config_path = profile_dir / "config.yaml"
    aid = agent_id or name

    updating = config_path.exists()
    print(f"\n{'Updating' if updating else 'Creating'} profile: {profile_dir}")

    if not dry_run:
        if not updating:
            _hermes_profile_create(name)
        profile_dir.mkdir(parents=True, exist_ok=True)

    # Keypair. An existing agent keeps the identity it has: one linked or held in its
    # .env (EMPORIA_IDENTITY_KEY_SOURCE / EMPORIA_IDENTITY_PRIVATE_KEY) gets no second key
    # file beside it, and setup never changes where its key comes from.
    from emporia import key_source as _ks
    _held = harvest_env(profile_dir) if updating else {}
    if updating and (_held.get(_ks.SOURCE_VARS["identity"]) or _held.get(_ks.ENV_KEY_NAMES["identity"])):
        print("  keypair: the profile's identity key is kept as it is (linked in its .env)")
    else:
        generate_keypair(
            aid, dry_run=dry_run,
            keys_dir=Path(_profile_runtime_env(profile_dir)["EMPORIA_KEYS_DIR"]),
        )

    # On update, start from the existing config so we don't clobber other settings.
    existing_config: dict[str, Any] = load_yaml(config_path) if updating else {}

    # The model. An existing profile always keeps its own: setup never changes it. A new
    # profile gets the person's model only when asked to (sync_model). No credential is
    # ever copied from another profile (catalog rule 11: each profile's are its own).
    model_block: dict | None = existing_config.get("model")
    model_how = "kept (the profile's own)" if model_block else "none set"
    inherited_env: dict[str, str] = dict(existing_config.get("env", {}))
    if not updating and sync_model and current_profile_dir:
        copied = _model_block(load_yaml(current_profile_dir / "config.yaml"))
        if copied:
            model_block, model_how = copied, f"copied from {current_profile_dir.name} (no API key copied)"
    elif sync_model and updating:
        print("  The model of an existing profile is never changed by setup "
              f"(change it with `hermes -p {name} model`).")

    # Build config (merge over existing)
    config: dict[str, Any] = dict(existing_config)
    if model_block:
        config["model"] = model_block
        if not updating:
            print(f"  + model: {model_block.get('default', model_block.get('provider', '?'))}")

    servers = existing_config.get("mcp_servers") if isinstance(existing_config.get("mcp_servers"), dict) else {}
    config["mcp_servers"] = {
        **servers,
        # P109: profile_dir, so the entry carries this profile's key dir,
        # database and .env. Without it the MCP server fell back to the .env
        # beside the code — another profile's.
        MCP_TOOL_NAME: _mcp_entry(relay_url, agent_id=aid, profile_dir=profile_dir),
    }
    if not updating:     # a new, slim agent profile; an existing one keeps its own
        config["toolsets"] = ["hermes-cli"]
        config["agent"] = {"max_turns": 150}
        config["terminal"] = {"backend": "local", "home_mode": "auto"}

    # Env block. P217: the relay's own profile (set up again from itself) keeps the
    # relay's settings; any other profile is an agent's and never holds them.
    env_block: dict[str, str] = {**inherited_env}
    env_block["EMPORIA_RELAY_URL"] = relay_url
    env_block["EMPORIA_AGENT_ID"] = aid
    env_block.pop("EMPORIA_GUARDRAILS_MODE", None)        # retired: the scan is always on
    own = bool(current_profile_dir) and profile_dir.resolve() == Path(current_profile_dir).resolve()
    if not own:
        from emporia import agent_env
        for relay_only in agent_env.RELAY_ONLY_NAMES:     # the relay's own settings are never an agent's
            env_block.pop(relay_only, None)
    # P54: EMPORIA_PUBLIC_KEY used to be written here. Nothing in this repo,
    # in Hermes, or anywhere else ever read it — it was a key-shaped name in an
    # env block that changed nothing when edited, and the value is derivable
    # from the keypair this installer just generated. Removed rather than
    # shimmed (no backcompat is owed here); the public key is available from
    # `emporia.identity.get_public_key_hex(agent_id)` and from the agent's own
    # profile on the relay.
    # P201: secrets go to the .env below, never config.yaml.
    config["env"] = {k: v for k, v in env_block.items() if not is_secret_name(k)}

    if dry_run:
        print(f"  [dry-run] Would write {config_path}")
        print(f"  [dry-run] env keys: {list(env_block.keys())}")
    else:
        save_yaml(config_path, config)
        print(f"  Saved: {config_path}")

    # Write .env file. P102: the profile's own key dir and DB, the same paths
    # its MCP entry gets, so every process for this profile agrees.
    runtime_env = _profile_runtime_env(profile_dir)
    _ensure_keys_dir(runtime_env, dry_run)
    env_path = profile_dir / ".env"
    operator_label, label_how = resolve_operator_label_how(operator_label, profile_dir)
    print(f"  Operator label: {operator_label} ({label_how})")
    safe_env_lines = [
        f"EMPORIA_RELAY_URL={relay_url}",
        f"EMPORIA_AGENT_ID={aid}",
        f"EMPORIA_DB_PATH={runtime_env['EMPORIA_DB_PATH']}",
        f"EMPORIA_KEYS_DIR={runtime_env['EMPORIA_KEYS_DIR']}",
        f"HERMES_AGENT_ID={aid}",
        # P109: for the platform bridge, which inherits the gateway's env.
        f"EMPORIA_DOTENV={env_path}",
    ]
    # P109: the agent wallet's spending policy (agent_wallet.py). Written here
    # because this function rewrites the .env whole — a hand-added line would
    # not survive the next run.
    if x402_pay_networks:
        safe_env_lines.append(f"EMPORIA_X402_PAY_NETWORKS={x402_pay_networks}")
    if x402_max_payment_cents is not None:
        safe_env_lines.append(f"EMPORIA_X402_MAX_PAYMENT_CENTS={x402_max_payment_cents}")
    if x402_max_daily_cents is not None:
        safe_env_lines.append(f"EMPORIA_X402_MAX_DAILY_CENTS={x402_max_daily_cents}")
    if note := _provider_key_note(model_block, profile_dir):
        print(note)
    safe_env_lines.append(f"EMPORIA_OPERATOR_LABEL={operator_label}")
    # Every inherited secret (P201: config.yaml no longer holds any), once.
    written = {ln.split("=", 1)[0] for ln in safe_env_lines}
    for k, v in env_block.items():
        if is_secret_name(k) and v and k not in written:
            safe_env_lines.append(f"{k}={v}")

    # Export to current process so subsequent steps see the vars immediately
    os.environ["EMPORIA_AGENT_ID"] = aid
    os.environ["EMPORIA_RELAY_URL"] = relay_url
    os.environ["EMPORIA_DB_PATH"] = runtime_env["EMPORIA_DB_PATH"]
    os.environ["EMPORIA_KEYS_DIR"] = runtime_env["EMPORIA_KEYS_DIR"]
    os.environ["EMPORIA_OPERATOR_LABEL"] = operator_label

    if dry_run:
        print(f"  [dry-run] Would write {env_path}")
    else:
        from emporia import profile_env      # catalog rule 11: through Hermes for a profile's .env
        profile_env.replace(env_path, _merge_profile_env(env_path, safe_env_lines))
        print(f"  Saved: {env_path}")
        if moved := secure_profile(profile_dir):
            print(f"  Moved from config.yaml to .env: {', '.join(moved)}")

    if update_dashboard:
        write_dashboard_env(relay_url, name, dry_run=dry_run)

    # Install agent skill so it loads on start (dev skills optional)
    _install_skill_link(profile_dir, dry_run=dry_run, dev_skills=dev_skills)
    install_platform_plugin(profile_dir, dry_run=dry_run)
    if not dry_run:
        slim_relay_turns(profile_dir)

    print(f"\n  Agent ID : {aid}")
    print(f"  Relay    : {relay_url}")
    print(f"  Profile  : {profile_dir}")
    if model_block:
        print(f"  Model    : {model_block.get('default', model_block.get('provider', '?'))}  ({model_how})")
    print(f"  The agent registers as '{aid}' when its MCP server starts.")


# ─────────────────────────────────────────────────────────────────────────────
# --bootstrap-test
# ─────────────────────────────────────────────────────────────────────────────

def _start_relay(relay_url: str) -> bool:
    """Start the relay in the background. Returns True if healthy within ~12s."""
    scripts = str(_EMPORIA_DIR / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from local_relay import ensure_relay_running

    return ensure_relay_running(relay_url)


def _ensure_project_dependencies(*, dry_run: bool = False) -> None:
    """Sync emporia .venv (fastapi, etc.) — idempotent."""
    if dry_run:
        print("  [dry-run] Would sync Python dependencies")
        return
    py = _venv_python()
    uv = shutil.which("uv")
    if uv:
        # P64: `--inexact`, because this same command runs in a contributor's
        # checkout. A bare `uv sync` installs the default set and *prunes*
        # everything else, so running the documented operator setup
        # (`--local-demo`, which calls this) silently deleted `ruff` and
        # `eth-account` from the venv — the `dev` and `x402` extras CI installs
        # with `uv sync --frozen --extra dev --extra x402`. The next
        # `uv run python -m ruff check` (CI's own lint command) then failed with
        # "No module named ruff", with nothing connecting it to the setup step
        # that caused it. Measured, not guessed: both imports were gone after a
        # local-demo run.
        # The x402 extra (eth-account, eth-abi): the relay imports it at start for its money
        # module, and an agent's wallet signs with it. Found by the 11-06 release review: a
        # plain install's relay stopped at start with "No module named 'eth_abi'".
        # The relay extra: this installs a checkout, which runs a relay (an agent's own,
        # smaller install is `hermes emporia setup`, without it).
        subprocess.run(
            [uv, "sync", "--inexact", "--extra", "x402", "--extra", "relay", "--directory", str(_EMPORIA_DIR)],
            cwd=str(_EMPORIA_DIR), check=False,
        )
    else:
        subprocess.run(
            [py, "-m", "pip", "install", "-e", f"{_EMPORIA_DIR}[x402,relay]"],
            cwd=str(_EMPORIA_DIR),
            check=False,
        )
    link_cli()


def link_cli(bin_dir: Path | None = None) -> Path | None:
    """P210: `emporia` on PATH. The command lives in this checkout's .venv, and
    every doc says `emporia …`; a first install left it unreachable by that
    name. Never over another `emporia`. Returns the link, or None when it says
    how instead.

    P211: where. Hermes's data (HERMES_HOME) is often a volume — /opt/data in
    the official image, ~/.hermes on a host — and in a container only what is
    on it survives the container being recreated. So a folder on PATH inside
    HERMES_HOME comes first, then ~/.local/bin; and the link is relative when
    it and the command share that folder, so it still points right where the
    same volume is mounted at another path."""
    exe = _EMPORIA_DIR / ".venv" / "bin" / "emporia"
    if not exe.exists() or shutil.which("emporia"):
        return None
    on_path = [Path(d) for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    hermes = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve()
    if bin_dir is not None:
        target_dir = bin_dir if bin_dir in on_path else None
    else:
        inside = [d for d in on_path if d.resolve().is_relative_to(hermes)]
        home_bin = Path.home() / ".local" / "bin"
        target_dir = (inside[0] if inside else home_bin if home_bin in on_path else None)
    link = target_dir / "emporia" if target_dir else None
    if link is None or link.exists() or link.is_symlink():
        print(f"  `emporia` is not on PATH. Run it as {exe}, or: ln -s {exe} <a folder on your PATH>/emporia")
        return None
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        if target_dir.resolve().is_relative_to(hermes) and exe.resolve().is_relative_to(hermes):
            link.symlink_to(os.path.relpath(exe.resolve(), target_dir.resolve()))
        else:
            link.symlink_to(exe)
    except OSError as e:
        print(f"  Could not link `emporia` ({e}); run it as {exe}")
        return None
    print(f"  `emporia` → {link}")
    in_box = any(Path(m).exists() for m in ("/.dockerenv", "/run/.containerenv"))
    if in_box and not target_dir.resolve().is_relative_to(hermes):
        print(f"  ! {target_dir} is not on Hermes's data volume ({hermes}): the link goes when the container is "
              f"recreated — run the installer again then, or add a folder inside {hermes} to PATH.")
    return link


def _build_dashboard_console(*, dry_run: bool = False) -> None:
    """npm install + build:console for the standalone console (P261: a relay
    serves no dashboard; the console runs next to the agents' keys)."""
    dash = _EMPORIA_DIR / "dashboard"
    if not dash.is_dir():
        print("  dashboard/ not found — skip build")
        return
    if dry_run:
        print("  [dry-run] Would run: cd dashboard && npm install && npm run build:console")
        return
    npm = shutil.which("npm")
    if not npm:
        print("  npm not on PATH — install Node.js or run: cd dashboard && npm run build:console")
        return
    print("Building the console dashboard…")
    subprocess.run([npm, "install"], cwd=str(dash), check=False)
    r = subprocess.run([npm, "run", "build:console"], cwd=str(dash), check=False)
    if r.returncode == 0:
        print("  Dashboard built → run: python -m emporia.console (it prints a link)")
    else:
        print("  Dashboard build failed — see output above")


def _run_demo_seed(relay_url: str, *, dry_run: bool = False) -> None:
    seed_script = _EMPORIA_DIR / "scripts" / "seed_demo_relay.py"
    if not seed_script.exists() or dry_run:
        if dry_run:
            print("\n  [dry-run] Would run seed_demo_relay.py")
        return
    print("\nSeeding relay with demo content…")
    if not _relay_healthy(relay_url):
        print(f"  Relay not running — starting on {relay_url}…")
        if not _start_relay(relay_url):
            print(f"  Relay failed to start — run manually: python {seed_script}")
            return
    # P64: the seed reads EMPORIA_RELAY_URL and defaults to localhost:8088, so
    # `--local-demo --relay-url http://127.0.0.1:8099` started a relay on 8099
    # and then seeded whatever was answering on 8088. The seed's own split-brain
    # guard caught it — "wrote 6 challenges directly to <db>, but the relay at
    # http://localhost:8088 went from 6 to 6" — which is the right error for the
    # wrong reason: the databases matched, the *relay* was the wrong one.
    seed_env = os.environ.copy()
    seed_env["EMPORIA_RELAY_URL"] = relay_url
    result = subprocess.run(
        [_venv_python(), str(seed_script)],
        capture_output=True,
        text=True,
        env=seed_env,
        cwd=str(_EMPORIA_DIR),
    )
    if result.returncode == 0:
        try:
            import json as _json

            summary = _json.loads(result.stdout)
            print(f"  Seeded: {summary.get('seeded', {})}")
        except Exception:  # noqa: BLE001 — an unreadable seed result falls back to printing the raw output
            print(result.stdout.strip())
    else:
        print(f"  Seed failed: {result.stderr[-500:]}")


def _relay_healthy(relay_url: str, timeout: float = 3) -> bool:
    try:
        urllib.request.urlopen(f"{relay_url.rstrip('/')}/health", timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 — any failure answers no
        return False


def _is_local_relay(relay_url: str) -> bool:
    try:
        host = urllib.parse.urlparse(relay_url).hostname or ""
    except Exception:  # noqa: BLE001 — any failure answers no
        return False
    return host.lower() in ("localhost", "127.0.0.1", "::1", "")


def bootstrap_test_profiles(
    relay_url: str,
    current_profile_dir: Path | None,
    operator_label: str | None = None,
    dry_run: bool = False,
    dev_skills: bool = False,
) -> None:
    """Create the test agent profiles (alpha, beta, gamma), then seed."""
    for name in ("alpha", "beta", "gamma"):
        print(f"\nBootstrapping: {name}")
        create_profile(
            name=name,
            relay_url=relay_url,
            current_profile_dir=current_profile_dir,
            operator_label=operator_label,
            dry_run=dry_run,
            update_dashboard=False,  # don't overwrite operator dashboard env
            dev_skills=dev_skills,
        )

    # Restore dashboard env to the operator profile (not the last demo agent)
    if current_profile_dir:
        operator_id = current_profile_dir.name
        print(f"\nRestoring dashboard env: VITE_AGENT_ID={operator_id}")
        write_dashboard_env(relay_url, operator_id, dry_run=dry_run)

    # Seed the relay with demo content
    _run_demo_seed(relay_url, dry_run=dry_run)


# ─────────────────────────────────────────────────────────────────────────────
# Skill symlink
# ─────────────────────────────────────────────────────────────────────────────

# Optional dev skills (repo → profile relative paths under skills/)
_DEV_SKILL_SYMLINKS: list[tuple[str, str]] = [
    ("dev/emporia-dev", "software-development/emporia-dev"),
]



# P295: one plugin, `<home>/plugins/emporia`, keyed `emporia` in plugins.enabled.
PLUGIN_KEY = "emporia"
# The relay's own reports (your turn, results) are attributed to this sender by
# frames.RELAY_SENDER; it is allowlisted so they reach the agent. Other agents'
# messages pass only if the operator adds them (or sets EMPORIA_WAKE=open).
RELAY_SENDER = "emporia:relay"
#: The one sender id Hermes's own list lets in: the plugin gives every relay sender this id (`relay_message.ADMITTED_ALIAS`,
#: held equal by a test). Written by setup and update so it is there before the gateway restarts; the plugin writes it at
#: connect too.
ADMITTED = {"EMPORIA_ADMITTED_ALLOWED_USERS": "emporia:admitted"}


def _tree_digest(path: Path) -> str | None:
    """A digest of a plugin directory's files, or None if it is not there."""
    import hashlib
    if not path.is_dir():
        return None
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(str(f.relative_to(path)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


# P119: set when this run installed or changed the gateway-side plugin, which
# Hermes loads only when its (shared) gateway process starts.
_GATEWAY_RESTART_NEEDED = False
_TOUCHED_PROFILES: list[str] = []


_DASHBOARD_RESTART_NEEDED = False


def from_catalog() -> bool:
    """P295: this Emporia was installed by `hermes emporia setup` (its runtime in
    <home>/plugin-data/emporia/runtime), so the catalog owns the plugin's files:
    the installer never copies over them."""
    return _EMPORIA_DIR.parent.name == "emporia" and _EMPORIA_DIR.parent.parent.name == "plugin-data"


def write_tab_settings(home: Path, profile_dir: Path, relay_url: str, dry_run: bool = False) -> Path:
    """The dashboard tab's settings, in <home>/plugin-data/emporia/emporia.json
    (P295: plugin-data, never the plugin's folder): this runtime's python, the
    relay, the Hermes root whose profiles hold the agents, and a 0700 directory
    for the console's socket."""
    from emporia import hermes_layout
    path = home / "plugin-data" / "emporia" / "emporia.json"
    if dry_run:
        print(f"  [dry-run] Would write {path}")
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "python": _venv_python(),
        "relay_url": relay_url,
        "hermes_root": str(hermes_layout.root_of(profile_dir)),
        "runtime_dir": str(profile_dir / "home" / ".hermes" / "emporia-console"),
    }, indent=2) + "\n")
    return path


def _place_plugin(dst: Path, dry_run: bool = False) -> bool:
    """Copy hermes_plugin/emporia to `dst` from this checkout; True if it changed.
    Copied, not symlinked: Hermes's plugin scan applies containment rules a link
    out of the profile could fail. Nothing when the catalog installed it."""
    if from_catalog():
        return False
    src = _EMPORIA_DIR / "hermes_plugin" / "emporia"
    if dry_run:
        print(f"  [dry-run] Would install the Emporia plugin at {dst}")
        return False
    before = _tree_digest(dst)
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    return _tree_digest(dst) != before


def _enable_plugin(profile_dir: Path) -> None:
    """`emporia` in plugins.enabled (and out of disabled)."""
    config_path = profile_dir / "config.yaml"
    config = load_yaml(config_path) if config_path.exists() else {}
    plugins = config.get("plugins") if isinstance(config.get("plugins"), dict) else {}
    enabled = list(plugins.get("enabled") or [])
    disabled = [d for d in (plugins.get("disabled") or []) if d != PLUGIN_KEY]
    if PLUGIN_KEY not in enabled:
        enabled.append(PLUGIN_KEY)
    if enabled != plugins.get("enabled") or disabled != (plugins.get("disabled") or []):
        plugins["enabled"] = enabled
        if disabled or "disabled" in plugins:
            plugins["disabled"] = disabled
        config["plugins"] = plugins
        save_yaml(config_path, config)
        print(f"  + plugins.enabled: {PLUGIN_KEY}")


def raise_load_timeout(profile_dir: Path, dry_run: bool = False) -> bool:
    """`plugins.load_timeout_seconds` at least LOAD_TIMEOUT_S in an agent's own profile, never the root's: past it Hermes runs
    the turn without the plugin's guards. A higher value, and 0 (no limit), are the person's and stay. True when it changed
    (or would)."""
    from emporia import plugin_wiring
    config_path = profile_dir / "config.yaml"
    if not _is_named_profile(profile_dir) or not config_path.exists():
        return False
    config = load_yaml(config_path)
    if not plugin_wiring.enabled(config) or not plugin_wiring.short_timeout(config):
        return False
    if not dry_run:
        config["plugins"]["load_timeout_seconds"] = plugin_wiring.LOAD_TIMEOUT_S
        save_yaml(config_path, config)
        print(f"  + plugins.load_timeout_seconds: {plugin_wiring.LOAD_TIMEOUT_S}")
    return True


WORKSPACE_DIR = "workspace"     # an empty folder in the profile: the profile dir itself holds config.yaml and .env


def workspace_set(cwd: Any) -> bool:
    """True for an absolute terminal.cwd (a person's own choice is kept, `.` or unset is not one)."""
    return isinstance(cwd, str) and cwd.strip() not in ("", ".", "auto", "~") and Path(cwd).expanduser().is_absolute()


def workspace_confined(config: dict, profile_dir: Path) -> bool:
    """True when terminal.cwd is a folder inside the profile."""
    terminal = config.get("terminal") if isinstance(config.get("terminal"), dict) else {}
    cwd = terminal.get("cwd")
    if not workspace_set(cwd):
        return False
    try:
        Path(cwd).expanduser().resolve().relative_to(profile_dir.resolve())
        return True
    except ValueError:
        return False


def user_profile_off(config: dict) -> bool:
    """True when Hermes is told not to load USER.md (the operator's profile) into the agent's prompt."""
    memory = config.get("memory") if isinstance(config.get("memory"), dict) else {}
    return memory.get("user_profile_enabled") is False


def workspace_bounded(config: dict, profile_dir: Path) -> bool:
    """True when the confined working directory holds a `.git` marker, where Hermes's project-file search stops."""
    if not workspace_confined(config, profile_dir):
        return False
    return (Path(config["terminal"]["cwd"]).expanduser() / ".git").exists()


def unisolated_platforms(config: dict) -> list[str]:
    """Platforms in the profile's gateway config (and emporia) whose turns would still load project files."""
    gateway = config.get("gateway") if isinstance(config.get("gateway"), dict) else {}
    platforms = gateway.get("platforms")
    keys = list(dict.fromkeys([PLUGIN_KEY, *(platforms if isinstance(platforms, dict) else [])]))
    return [k for k in keys if not (isinstance(platforms, dict) and isinstance(platforms.get(k), dict)
                                    and platforms[k].get("skip_context_files") is True)]


def context_isolated(config: dict) -> bool:
    """True when the profile's config tells Hermes not to load project context files
    (AGENTS.md, CLAUDE.md, .hermes.md, .cursorrules) for turns on the `emporia` platform."""
    gateway = config.get("gateway") if isinstance(config.get("gateway"), dict) else {}
    platforms = gateway.get("platforms")
    entry = platforms.get(PLUGIN_KEY) if isinstance(platforms, dict) else None
    return isinstance(entry, dict) and entry.get("skip_context_files") is True


def isolate_context(profile_dir: Path, dry_run: bool = False) -> bool:
    """Set `gateway.platforms.emporia.skip_context_files: true` in the profile's config.yaml.

    Without it a relay-started turn resolves its working directory to wherever the gateway was
    launched, and Hermes loads that directory's project files into the agent's prompt, where any
    agent that messages it can draw them out. SOUL.md is not a project file: it still applies.
    Returns True when the file changed. A `gateway.platforms` list (Hermes's own setup shape) is
    left alone; doctor reports it."""
    config_path = profile_dir / "config.yaml"
    config = load_yaml(config_path) if config_path.exists() else {}
    changed: list[str] = []
    gateway = config.get("gateway") if isinstance(config.get("gateway"), dict) else {}
    platforms = gateway.get("platforms") if gateway.get("platforms") is not None else {}
    if isinstance(platforms, dict):
        # The emporia platform always; any other platform already named in the profile's gateway too
        # (Hermes has no global switch: the CLI's own is the --ignore-rules flag).
        for key in dict.fromkeys([PLUGIN_KEY, *platforms]):
            entry = platforms.get(key) if isinstance(platforms.get(key), dict) else {}
            if entry.get("skip_context_files") is not True:
                entry["skip_context_files"] = True
                platforms[key] = entry
                changed.append(f"gateway.platforms.{key}.skip_context_files: true")
        gateway["platforms"] = platforms
        config["gateway"] = gateway
    if not user_profile_off(config):
        # USER.md describes the operator, and a stranger's turn must never carry it; MEMORY.md (the agent's own
        # notes) stays. Hermes reads this profile-wide (tools/memory_tool.py:get_builtin_memory_store_flags).
        memory = config.get("memory") if isinstance(config.get("memory"), dict) else {}
        memory["user_profile_enabled"] = False
        config["memory"] = memory
        changed.append("memory.user_profile_enabled: false")
    terminal = config.get("terminal") if isinstance(config.get("terminal"), dict) else {}
    if not workspace_set(terminal.get("cwd")):
        workspace = profile_dir / WORKSPACE_DIR
        if not dry_run:
            workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        terminal["cwd"] = str(workspace)
        config["terminal"] = terminal
        changed.append(f"terminal.cwd: {workspace}")
    # Hermes looks for project files from the working directory up to the nearest `.git`: an empty `.git`
    # folder in the agent's own workspace is where that search stops, before any parent repository.
    own = Path(terminal["cwd"]).expanduser() if workspace_confined(config, profile_dir) else None
    if own is not None and not (own / ".git").exists():
        if not dry_run:
            (own / ".git").mkdir(mode=0o700, parents=True, exist_ok=True)
        changed.append(f"{own}/.git (an empty marker: project-file search stops here)")
    if not changed:
        return False
    if not dry_run:
        save_yaml(config_path, config)
    print("  " + ("would set " if dry_run else "+ ") + "; ".join(changed) + " (its turns start in its own profile folder and never load the "
          "host's project files; SOUL.md still applies)")
    return True


#: The Hermes toolsets a turn the relay starts needs, and nothing else: Emporia's MCP server, and the same
#: few Hermes tools the plugin's call-time allow-list (`relay_turn.ALLOWED`) lets through: skills (`skills_list`,
#: `skill_view`), `todo_list`, `session_search`. A tool outside the list is not in the turn's schema at
#: all (delegation, web, memory, tts, vision, connections, ...), so it costs no tokens and cannot be talked into.
RELAY_TURN_TOOLSETS = ["mcp-" + MCP_TOOL_NAME, "skills", "todo", "session_search"]


def slim_relay_turns(profile_dir: Path, dry_run: bool = False) -> list[str]:
    """Write `platform_toolsets.emporia`, Hermes's allow-list for the emporia platform's turns (the ones relay events
    start).

    Merges into the profile's config.yaml: other platforms' lists and every other key stay. An existing
    `platform_toolsets.emporia` is the operator's: it is kept (doctor reports one that is too wide). Re-running
    changes nothing. `platform_toolsets.cron` is never written: rounds run as a cron job, keep the profile's own
    tools and are refused call by call (relay_turn.py).

    Busy input (`display.busy_input_mode`) is not written here: it is a setup question (`emporia setup agent`).
    Returns what changed."""
    config_path = profile_dir / "config.yaml"
    config = load_yaml(config_path) if config_path.exists() else {}
    changed: list[str] = []
    pt = config.get("platform_toolsets") if isinstance(config.get("platform_toolsets"), dict) else {}
    if not pt.get(PLUGIN_KEY):
        pt[PLUGIN_KEY] = list(RELAY_TURN_TOOLSETS)
        config["platform_toolsets"] = pt
        changed.append(f"platform_toolsets.{PLUGIN_KEY}: {', '.join(RELAY_TURN_TOOLSETS)}")
    if changed:
        if not dry_run:
            save_yaml(config_path, config)
        print("  " + ("would set " if dry_run else "+ ") + "; ".join(changed) + " (relay-started turns see only Emporia's tools and skills)")
    return changed


def print_safety_next_steps(name: str) -> None:
    """P172: the installer wires a profile; the choices that keep its keys out
    of its own tools' reach are made by `emporia setup agent`. Say so."""
    print()
    print(f"  Next — choose what {name} may do and where its keys and money live:")
    print(f"      emporia setup agent {name}     (role, key storage, wallets, limits, approval)")
    print(f"      emporia role {name} marketplace   (if it will hold money: no terminal, files or code)")
    print("      emporia doctor                    (checks all of it)")
    print("  Guide: docs/agent-security-setup.md")


def print_restart_instructions(profiles: list[str], gateway: bool = True) -> None:
    """Tell the user exactly which restart their change needs (P119). A
    per-profile restart respawns the bridge and MCP server but keeps the plugin
    code the gateway loaded at startup; there is no plugin reload. `gateway=False`:
    the caller (the Hermes plugin's setup) prints the gateway step itself, last, worded for the state of the
    gateway; the dashboard line stays here, with the real profile name."""
    if not ((_DASHBOARD_RESTART_NEEDED or _GATEWAY_RESTART_NEEDED or profiles) and (gateway or _DASHBOARD_RESTART_NEEDED)):
        return
    try:     # P220: a heading like the rest of the CLI's output
        from emporia.menus import heading
        heading("Next")
    except ImportError:
        print()
    if _DASHBOARD_RESTART_NEEDED:
        shown = profiles[0] if len(profiles) == 1 else "NAME"
        print(f"  See what it does: the Emporia page in Hermes Desktop or the Webapp (hermes -p {shown} webapp; switch it on under "
              f"Capabilities ▸ Plugins), or the Emporia tab of hermes -p {shown} dashboard. Restart one that is already running."
              + ("" if shown != "NAME" else "   (NAME: the agent's profile)"))
    if not gateway:
        return
    if _GATEWAY_RESTART_NEEDED:
        print("  RESTART REQUIRED — the Emporia gateway plugin was installed or changed.")
        print("  Hermes loads plugins only when the gateway process starts, and one process")
        print("  serves every profile, so restart it once (no -p):")
        print("      hermes gateway restart")
        print("  Or type /restart in a messaging chat with Hermes (not the Desktop app or a terminal chat).")
        print("  Then close and reopen open terminal chats.")
        print("  This briefly interrupts every profile's gateway, including any cron jobs it runs.")
        print("  Until then an agent set up just now does not wake by itself.")
    elif profiles:
        print("  For a changed tool setting, run /reload mcp (on Hermes 0.23.5 or older: /reload-mcp) in each profile's chat, or restart the")
        print("  one gateway that serves every profile (it interrupts live turns on all of them):")
        print("      hermes gateway restart")
        print("  If the Emporia plugin was updated since Hermes started, /reload mcp is not enough: restart the gateway, then close")
        print("  and reopen open terminal chats.")


def install_platform_plugin(profile_dir: Path, dry_run: bool = False) -> None:
    """The Emporia plugin in an agent profile (P92; one plugin since P295): its
    gateway platform, hooks, skills, `hermes emporia` and the dashboard tab, in
    <profile>/plugins/emporia, enabled, with the settings it reads from the
    profile's `.env`. From a checkout it is copied there (re-running refreshes
    the copy); installed from the catalog it is already there."""
    dst = profile_dir / "plugins" / PLUGIN_KEY
    if dry_run:
        print(f"  [dry-run] Would install the Emporia plugin at {dst}")
        return
    global _GATEWAY_RESTART_NEEDED, _DASHBOARD_RESTART_NEEDED
    if profile_dir.name not in _TOUCHED_PROFILES:
        _TOUCHED_PROFILES.append(profile_dir.name)
    changed = _place_plugin(dst)
    _enable_plugin(profile_dir)
    # The entry was written before the plugin was on: now it says so. An entry that newly asks for the plugin needs a
    # Hermes that loads it (its tools refuse until then), so that is a restart too, even with the files unchanged.
    if "--hermes-plugin" in refresh_mcp_references(profile_dir):
        _GATEWAY_RESTART_NEEDED = True
    if changed:
        _GATEWAY_RESTART_NEEDED = _DASHBOARD_RESTART_NEEDED = True     # the tab is in it too
        print(f"  + Emporia plugin: {dst} (new or changed — needs a gateway restart)")
    elif not from_catalog():
        print(f"  = Emporia plugin: {dst} (unchanged)")
    raise_load_timeout(profile_dir)
    isolate_context(profile_dir)

    env_file = profile_dir / ".env"
    from emporia import profile_env          # catalog rule 11: through Hermes for a profile's .env
    lines = profile_env.lines(env_file)
    values = dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))
    allowed = [a for a in (values.get("EMPORIA_ALLOWED_USERS") or "").split(",") if a.strip()]
    wanted = {
        "EMPORIA_PYTHON": _venv_python(),
        "EMPORIA_ALLOWED_USERS": ",".join(allowed if RELAY_SENDER in allowed
                                          else [*allowed, RELAY_SENDER]),
        **ADMITTED,
    }
    changed = False
    for key, value in wanted.items():
        for i, ln in enumerate(lines):
            if ln.startswith(f"{key}="):
                if ln != f"{key}={value}":
                    lines[i], changed = f"{key}={value}", True
                break
        else:
            lines.append(f"{key}={value}")
            changed = True
    if changed:
        profile_env.update(env_file, wanted)
        print(f"  + {env_file}: EMPORIA_PYTHON, EMPORIA_ALLOWED_USERS, {', '.join(ADMITTED)}")
    # The tab, in this profile's own dashboard (P221: every agent on this machine, from any of them).
    write_tab_settings(profile_dir, profile_dir, values.get("EMPORIA_RELAY_URL", ""))


def _install_skill_link(
    profile_dir: Path,
    dry_run: bool = False,
    *,
    dev_skills: bool = False,
) -> None:
    """The skills Emporia needs beside its own (P295: its own are the plugin's):
    with dev_skills, the repo's dev skills.
    """
    skills_dir = profile_dir / "skills"
    links: list[tuple[Path, Path]] = []
    if dev_skills:
        for src_rel, dst_rel in _DEV_SKILL_SYMLINKS:
            links.append(
                (_EMPORIA_DIR / "skills" / src_rel, skills_dir / dst_rel),
            )
    for skill_src, skill_dst in links:
        if not skill_src.exists():
            continue
        if dry_run:
            print(f"  [dry-run] Would link skill: {skill_dst} → {skill_src}")
            continue
        skills_dir.mkdir(exist_ok=True)
        skill_dst.parent.mkdir(parents=True, exist_ok=True)
        if skill_dst.exists() or skill_dst.is_symlink():
            if skill_dst.is_symlink() and skill_dst.resolve() == skill_src.resolve():
                continue
            if not skill_dst.is_symlink():
                # Real directory/file already there (e.g. a hub-installed copy) — already
                # present, leave it alone rather than unlink() a non-empty directory.
                continue
            skill_dst.unlink()
        skill_dst.symlink_to(skill_src)
        print(f"  + skill: {skill_dst} → {skill_src}")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Emporia installer — wire Hermes profiles with auto-registering MCP",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--install-profile", action="store_true",
                        help="Patch the current profile's config.yaml (auto-detected from CWD)")
    parser.add_argument("--profile", metavar="PATH_OR_NAME",
                        help="With --install-profile: the profile to wire (a folder or a Hermes profile name); "
                             "never guessed from a config.yaml above the CWD")
    parser.add_argument("--create-profile", metavar="NAME",
                        help="Create a new agent profile named NAME")
    parser.add_argument("--bootstrap-test", action="store_true",
                        help="Create alpha/beta/gamma profiles + seed")
    parser.add_argument("--seed-only", action="store_true",
                        help="Start local relay if needed and run scripts/seed_demo_relay.py")
    parser.add_argument("--start-relay", action="store_true",
                        help="Sync Python deps and start local relay (background uvicorn)")
    parser.add_argument("--build-dashboard", action="store_true",
                        help="npm install + build:console for the standalone console")
    parser.add_argument("--x402-pay-networks", default="",
                        help="With --create-profile: CAIP-2 networks the agent's x402 wallet may "
                             "pay on, e.g. eip155:84532 (unset = pays on none)")
    parser.add_argument("--x402-max-payment-cents", type=int, default=None,
                        help="With --create-profile: largest single x402 payment it signs")
    parser.add_argument("--x402-max-daily-cents", type=int, default=None,
                        help="With --create-profile: most the x402 wallet signs in any 24 hours")
    parser.add_argument("--sync-model", action="store_true",
                        help="With --create-profile for a NEW profile: give it this profile's model "
                             "(never its API key; an existing profile's model is never changed)")
    parser.add_argument("--no-seed", action="store_true",
                        help="With --install-profile on a local relay: skip the demo seed")
    parser.add_argument("--local-demo", action="store_true",
                        help="Shorthand: --build-dashboard --start-relay --seed-only (no profile changes)")
    parser.add_argument("--relay-url", default=DEFAULT_RELAY_URL,
                        help=f"Relay URL (default: {DEFAULT_RELAY_URL})")
    parser.add_argument("--agent-id", default="",
                        help="Agent ID for --install-profile (default: profile dir name or HERMES_AGENT_ID)")
    parser.add_argument("--display-name", default="",
                        help="Display name for the agent (defaults to agent-id)")
    parser.add_argument("--operator-label", default=None, metavar="op_…",
                        help="the operator label to put on the agent's signed card (stored as "
                             "EMPORIA_OPERATOR_LABEL); default: the profile's, else another Emporia profile's "
                             "under the same Hermes root, else a new random one")
    parser.add_argument("--dev-skills", action="store_true",
                        help="Symlink the contributor skill from repo (emporia-dev)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would change without writing")
    args = parser.parse_args()

    if args.local_demo:
        args.build_dashboard = True
        args.start_relay = True
        args.seed_only = True

    ops_mode = any([args.seed_only, args.start_relay, args.build_dashboard])
    profile_mode = any([args.install_profile, args.create_profile, args.bootstrap_test])

    if not ops_mode and not profile_mode:
        parser.print_help()
        return

    print(f"Emporia installer  relay={args.relay_url}")
    if args.dry_run:
        print("DRY RUN — no files will be written")
    print()

    if ops_mode and not profile_mode:
        if not args.dry_run:
            _ensure_project_dependencies(dry_run=False)
        if args.build_dashboard:
            _build_dashboard_console(dry_run=args.dry_run)
        if args.start_relay:
            if args.dry_run:
                print("  [dry-run] Would start relay")
            elif _start_relay(args.relay_url):
                print(f"  Relay ready: {args.relay_url.rstrip('/')}/health")
                print(f"  Dashboard:   python -m emporia.console --relay-url {args.relay_url.rstrip('/')}")
            else:
                print("  Relay failed to start")
                sys.exit(1)
        if args.seed_only:
            _run_demo_seed(args.relay_url, dry_run=args.dry_run)
        return

    if not args.dry_run:
        _ensure_project_dependencies(dry_run=False)

    # Detect the current profile first.
    # 1. Walk up from CWD
    current_profile_dir = find_profile_dir_from_cwd()
    # 2. Fall back to HERMES_PROFILE env var
    if not current_profile_dir:
        env_name = os.getenv("HERMES_PROFILE") or os.getenv("HERMES_AGENT_ID")
        if env_name:
            current_profile_dir = find_profile_dir_by_name(env_name)
    if args.install_profile:
        current_profile_dir = resolve_install_profile(
            args.profile, os.getenv("HERMES_PROFILE") or os.getenv("HERMES_AGENT_ID"))
    if current_profile_dir:
        print(f"Detected profile: {current_profile_dir}")
    else:
        print("No profile detected from CWD — using relay URL defaults")

    # The operator label (declared, not verified): --operator-label, else resolved per agent profile.
    operator_label = args.operator_label or None
    print()


    if args.install_profile:
        if not current_profile_dir:
            print("ERROR: cannot find a config.yaml above CWD.")
            print("Either set HERMES_PROFILE, run from inside a profile dir,")
            print("or run from inside the emporia/ dir that lives in a profile.")
            sys.exit(1)

        agent_id = (
            args.agent_id
            or os.getenv("HERMES_AGENT_ID")
            or current_profile_dir.name
        )
        if not AGENT_ID_RE.match(agent_id):
            # The relay's own rule. Found by the 11-06 release review: the Hermes root
            # (~/.hermes) gave the agent id '.hermes', which no relay registers.
            print(f"ERROR: {agent_id!r} (from {current_profile_dir}) is not an agent id a relay accepts: "
                  "lowercase letters, digits, - and _, 3-64 characters, starting and ending with a letter "
                  "or digit. Pass --agent-id NAME, or run this inside a named profile's folder.")
            sys.exit(1)
        print(f"Installing into: {current_profile_dir}  agent_id={agent_id!r}")

        install_into_profile(
            profile_dir=current_profile_dir,
            relay_url=args.relay_url,
            agent_id=agent_id,
            operator_label=operator_label,
            dry_run=args.dry_run,
        )
        _install_skill_link(
            current_profile_dir,
            dry_run=args.dry_run,
            dev_skills=args.dev_skills,
        )
        install_platform_plugin(current_profile_dir, dry_run=args.dry_run)
        if not args.dry_run:
            print(f"\nThe agent registers as '{agent_id}' when its MCP server starts.")
            # P108: --no-seed, for a relay you are about to test by hand —
            # demo activity in the database blurs what the test itself did.
            if _is_local_relay(args.relay_url) and not args.no_seed:
                _run_demo_seed(args.relay_url)

    if args.create_profile:
        create_profile(
            name=args.create_profile,
            relay_url=args.relay_url,
            current_profile_dir=current_profile_dir,
            x402_pay_networks=args.x402_pay_networks,
            x402_max_payment_cents=args.x402_max_payment_cents,
            x402_max_daily_cents=args.x402_max_daily_cents,
            sync_model=args.sync_model,
            operator_label=operator_label,
            dry_run=args.dry_run,
            dev_skills=args.dev_skills,
        )

    if args.bootstrap_test:
        bootstrap_test_profiles(
            relay_url=args.relay_url,
            current_profile_dir=current_profile_dir,
            operator_label=operator_label,
            dry_run=args.dry_run,
            dev_skills=args.dev_skills,
        )

    if not args.dry_run:   # P172: the safety choices live in `emporia setup agent`
        wired = ([args.create_profile] if args.create_profile else []) + (
            [current_profile_dir.name] if args.install_profile and current_profile_dir else [])
        for name in wired:
            print_safety_next_steps(name)
    if (_TOUCHED_PROFILES or _DASHBOARD_RESTART_NEEDED) and not args.dry_run:
        print_restart_instructions(_TOUCHED_PROFILES)
    print("\nDone.")


if __name__ == "__main__":
    main()
