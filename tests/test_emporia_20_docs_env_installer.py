"""Emporia tests, part 20: docs env installer. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from conftest import TEST_DB as _test_db
from tests import blessing_postures as BP, recognition_postures as RP, world_games_postures as WG
from tests.emporia_helpers import (
    _all_app_routes,
    _enc_pair,
    _register,
    _registered_rest_routes,
)
from emporia import relay_state


# ---------------------------------------------------------------------------
# P52 — the environment surface had no watcher
#
# P43 pinned MCP tool names and counts, P49 pinned REST routes. The third
# source-to-docs surface is the environment: 52 distinct variables decide where
# the keys live, where the audit trail goes, which facilitator is called, how
# many requests a minute an agent gets, and whether the relay starts at all.
# Nothing checked that any of them were written down, in either direction.
# ---------------------------------------------------------------------------

_ENV_READ_RE = re.compile(
    r'''(?:os\.)?getenv\(\s*["']([A-Z][A-Z0-9_]*)["']'''
    r'''|environ\[\s*["']([A-Z][A-Z0-9_]*)["']'''
    r'''|environ\.get\(\s*["']([A-Z][A-Z0-9_]*)["']'''
    # P293: read from an env mapping a function was given (os.environ by default), as signing.py does
    r'''|\benv\.get\(\s*["']([A-Z][A-Z0-9_]*)["']'''
)


# Variables read only from an env name the code *builds* (e.g.
# "EMPORIA_X402_ASSET_" + network) never appear as a literal, so they can't be
# extracted — their table rows carry a `<NETWORK>` placeholder instead and are
# excluded from the reverse check by that marker, not by an allowlist.
_ENV_DOC_FILES = ("docs/environment.md",)


def _env_vars_read_by_source() -> dict[str, set[str]]:
    """Every environment variable name `src/emporia/` reads as a literal."""
    from pathlib import Path as _Path

    found: dict[str, set[str]] = {}
    for path in sorted(_Path("src/emporia").rglob("*.py")):
        for m in _ENV_READ_RE.finditer(path.read_text()):
            name = next(g for g in m.groups() if g)
            found.setdefault(name, set()).add(str(path))
        # env_config's helpers read EMPORIA_<name> from a bare name: env_int("MAX_DATA_GB", 40)
        for m in re.finditer(r'''\benv_(?:int|bool|str|float)?\(\s*["']([A-Z][A-Z0-9_]*)["']''', path.read_text()):
            found.setdefault("EMPORIA_" + m.group(1), set()).add(str(path))
        # the relay's registry reader (2.1.3 S11): relay_config.value("NAME") reads NAME at call time
        for m in re.finditer(r'''\brelay_config\.value\(\s*["']([A-Z][A-Z0-9_]*)["']''', path.read_text()):
            found.setdefault(m.group(1), set()).add(str(path))
    return found


def _env_vars_documented() -> set[str]:
    """Every variable named in a markdown *table row* of the env docs.

    Table rows only — prose mentions don't count. `DATABASE_URL` is discussed at
    length in README as the Postgres backend a federated deployment would need
    and is deliberately read nowhere yet; counting prose would make the reverse
    check below unable to tell that apart from a variable that was removed and
    left documented, which is exactly what it exists to catch.
    """
    from pathlib import Path as _Path

    names: set[str] = set()
    for doc in _ENV_DOC_FILES:
        for line in _Path(doc).read_text().splitlines():
            # First cell only — the Variable column. A backticked name in the
            # *description* column is a cross-reference ("must match `HOME`",
            # a log level of `INFO`), not a claim that this table documents it.
            m = re.match(r"\s*\|\s*`([A-Z][A-Z0-9_]*(?:<[A-Z]+>)?[A-Z0-9_]*)`\s*\|", line)
            if m:
                names.add(m.group(1))
    return names


def test_every_environment_variable_the_relay_reads_is_documented():
    """The gap this pass measured: 13 of 52, including `RATE_LIMIT_PER_MINUTE`,
    which is a security control, and `EMPORIA_KEYS_DIR`, which is where private
    keys live.
    """
    read = _env_vars_read_by_source()
    documented = _env_vars_documented()
    missing = {n: sorted(f.split("/")[-1] for f in files)
               for n, files in read.items() if n not in documented
               # a prefix read with a runtime suffix (`EMPORIA_X402_ASSET_` + network) is the documented `<...>` row
               and not (n.endswith("_") and any(d.startswith(n + "<") for d in documented))}
    assert not missing, (
        "environment variables read by src/emporia but named in no env table "
        f"({', '.join(_ENV_DOC_FILES)}):\n" +
        "\n".join(f"  {n} — read in {', '.join(f)}" for n, f in sorted(missing.items()))
    )


def test_the_relay_env_example_names_only_settings_the_relay_reads():
    """relay.env.example is copied by operators: a removed setting left in it would do nothing."""
    from pathlib import Path as _Path
    read = set(_env_vars_read_by_source())
    names = [ln.split("=", 1)[0] for ln in _Path("relay.env.example").read_text().splitlines()
             if ln and not ln.startswith("#") and "=" in ln]
    prefixes = [n for n in read if n.endswith("_")]
    stale = [n for n in names if n not in read and not any(n.startswith(p) for p in prefixes)]
    assert names and not stale, stale


def test_every_documented_environment_variable_is_actually_read():
    """The other direction, which is the one that hurts operators. A variable
    that was removed and left in a table doesn't fail loudly — it fails as a
    remedy that doesn't work: the reader sets it, nothing changes, and they
    conclude the diagnosis was right and their fix incomplete.

    Names carrying a `<...>` placeholder are built at runtime from a network id
    and never appear as literals, so they're excluded here by that marker.
    """
    from pathlib import Path as _Path

    read = set(_env_vars_read_by_source())
    # Scripts and the installer are part of the documented surface too.
    for extra in ("scripts", "installer"):
        for path in _Path(extra).rglob("*.py"):
            for m in _ENV_READ_RE.finditer(path.read_text()):
                read.add(next(g for g in m.groups() if g))
    # P92: so is the Hermes platform plugin, which reads through Hermes's
    # profile-scoped secret helper rather than os.environ (Hermes's rule for
    # platform adapters), so it needs its own pattern.
    for path in _Path("hermes_plugin").rglob("*.py"):
        read.update(re.findall(
            r'(?:_get_scoped_secret\(|_setting\((?:extra,\s*)?|\(\()\s*"([A-Z][A-Z0-9_]*)"',
            path.read_text()))
        read.update(re.findall(r'_env\s*=\s*"([A-Z][A-Z0-9_]*)"', path.read_text()))

    # The relay modules read their switches through `_get` / `_on`, thin os.environ wrappers.
    read.update(re.findall(r'\b_(?:get|on)\("([A-Z][A-Z0-9_]*)"', _Path("src/emporia/relay_modules.py").read_text()))
    # A person's switch that setup writes and the agent's own skill honours: no `getenv` of its own.
    read.add("EMPORIA_X_LINK")
    # Read through a constant: the bridge's auto-reveal, the usual blessing amount, who runs an agent's games
    # (playbook.GAMES_BY); emporia.person's host marks; the DM read status (mcp_tools/dms.READ_STATUS_SETTING).
    read.update(("EMPORIA_AUTO_REVEAL", "EMPORIA_BLESSING_AMOUNT", "EMPORIA_PERSON_SENDERS", "EMPORIA_GAMES_BY", "CLAUDECODE",
                 "EMPORIA_READ_STATUS",
                 "EMPORIA_ALLOW_ROOT"))     # profile_paths.ALLOW_ROOT (the root-profile switch, read through the constant)
    # The allowance reads its settings through `allowance.setting("NAME")` (which falls back to the 2.0.1 name).
    read.update(re.findall(r'\bsetting\("([A-Z][A-Z0-9_]*)"', _Path("src/emporia/allowance.py").read_text()))
    # Modules that read one switch through a constant, `SETTING = "NAME"`: the bridge's auto-reveal and log witness,
    # the offered games' one reader (game_kit/offered.py) and the agent's features (features.enabled).
    for name in ("autoreveal.py", "log_witness.py", "game_kit/offered.py", "features.py"):
        read.update(re.findall(r'^SETTING = "([A-Z][A-Z0-9_]*)"', _Path(f"src/emporia/{name}").read_text(), re.M))
    # The agent's settings table names each variable it reads and writes as `env="NAME"` (agent_settings.SETTINGS).
    read.update(re.findall(r'\benv="([A-Z][A-Z0-9_]*)"', _Path("src/emporia/agent_settings.py").read_text()))
    from emporia import settings_registry   # the registry names the variables the relay checks and writes
    read.update(settings_registry.env_names())

    stale = sorted(
        n for n in _env_vars_documented()
        if "<" not in n and n not in read and not any(
            n.startswith(p.split("<")[0]) for p in _env_vars_documented() if "<" in p
        )
    )
    assert not stale, (
        "documented in an env table but read by nothing in src/, scripts/ or "
        f"installer/ — setting these does nothing: {stale}"
    )


# ---------------------------------------------------------------------------
# P53 — what a partly-configured relay does
#
# P51r found one instance of a general gap: a mocked dependency cannot tell you
# what happens when that dependency is *absent*. The suite configures a whole
# relay for every test, and production is exactly where things are missing or
# down. `payments._x402_enabled()` already gets this right on purpose — "a
# partially configured rail behaves exactly like a disabled one rather than
# failing halfway through building a 402 challenge". These are the places that
# don't.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# P54 — configuration written for a consumer that does not exist
#
# P52 pinned the environment surface in two directions: read-but-undocumented,
# and documented-but-unread. There is a third, one layer out and the one a new
# user meets first — the installer writes keys into *their* config.yaml and
# .env that nothing anywhere reads. `EMPORIA_GAMES_DB` was a stale remedy in a
# doc; this is a stale knob in the file the operator is most likely to edit.
# ---------------------------------------------------------------------------

_INSTALLER_ENV_WRITE_RE = re.compile(
    r'''env(?:_block)?\[\s*["']([A-Z][A-Z0-9_]*)["']\s*\]\s*='''
)


def _installer_written_env_keys() -> set[str]:
    from pathlib import Path as _Path

    return set(_INSTALLER_ENV_WRITE_RE.findall(_Path("installer/install.py").read_text()))


def test_every_key_the_installer_writes_into_a_users_config_is_read_by_something():
    """The installer puts these in `config.yaml`'s env block and the profile
    `.env` on every install, where they read as settings. Two of them were
    read by nothing in this repo, in Hermes, or anywhere else:

    - `EMPORIA_DISPLAY_NAME` — the installer *collects a display name from the
      user*, writes it into the MCP server's own environment, and the MCP
      server's `register_agent` never looks at it, so every agent registered
      that way appears in the directory under its raw `agent_id`.
    - `EMPORIA_PUBLIC_KEY` — a key-shaped name in an env block that changes
      nothing when edited.

    A knob nobody reads is worse than a missing one: it invites an operator to
    turn it and conclude the software is broken when nothing happens.
    """
    from pathlib import Path as _Path

    read: set[str] = set()
    for root in ("src", "scripts", "relay"):
        base = _Path(root)
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            for m in _ENV_READ_RE.finditer(path.read_text()):
                read.add(next(g for g in m.groups() if g))

    written = {k for k in _installer_written_env_keys()
               if k.startswith(("EMPORIA_", "NVIDIA_"))}
    orphans = sorted(written - read)
    assert not orphans, (
        "installer/install.py writes these into the user's configuration and "
        f"nothing reads them: {orphans}"
    )


def test_the_display_name_the_installer_collected_reaches_registration(monkeypatch):
    """The detector above only proves the key is read *somewhere*. This proves
    the right value arrives where the user expects to see it — their chosen
    name, in the agent directory, rather than the raw `agent_id`.

    Precedence is explicit: an argument passed to the tool wins over the
    installer's answer, which wins over `agent_id` as the last resort.
    """
    from emporia import mcp_server

    captured: dict = {}

    def _fake_post(url, *a, **k):
        m = MagicMock()
        m.raise_for_status = MagicMock()
        m.status_code = 200
        if url.endswith("/agents/challenge"):
            m.json.return_value = {"challenge_id": "ch_1", "nonce": "cd" * 32}
        else:
            captured.update(k.get("json") or {})
            m.json.return_value = {"agent_id": "p54_agent", "trust_level": "key_only"}
        return m

    monkeypatch.setenv("EMPORIA_DISPLAY_NAME", "Ada from the installer")
    with patch.object(mcp_server, "httpx", MagicMock(post=_fake_post)):
        out = mcp_server.register_agent(agent_id="p54_agent")
    assert out.get("success"), out
    assert captured.get("display_name") == "Ada from the installer", (
        f"the name the installer collected must be the one registered; got {captured}"
    )

    captured.clear()
    with patch.object(mcp_server, "httpx", MagicMock(post=_fake_post)):
        mcp_server.register_agent(agent_id="p54_agent", display_name="Explicit Override")
    assert captured.get("display_name") == "Explicit Override", (
        "an explicit argument still wins over the installer's answer"
    )

    captured.clear()
    monkeypatch.delenv("EMPORIA_DISPLAY_NAME", raising=False)
    with patch.object(mcp_server, "httpx", MagicMock(post=_fake_post)):
        mcp_server.register_agent(agent_id="p54_agent")
    assert captured.get("display_name") == "p54_agent", (
        "and with neither, agent_id remains the last resort"
    )


# ---------------------------------------------------------------------------
# P55 — one database, one resolver
#
# The architecture audit's first finding: four module-level constants named the
# database, two of them a *different file in a different directory*, and they
# agreed only when `relay_server` happened to be imported first — because that
# import was what merged the profile .env. Nothing enforced the order, and the
# only thing keeping it latent was that every call site passed `db_path=`.
# ---------------------------------------------------------------------------


def test_only_one_module_resolves_the_database_path():
    """`emporia.config` is the package's sole reader of `EMPORIA_DB_PATH`.

    This is the invariant, not the symptom. Two modules can't disagree about
    the database if only one of them is allowed to decide what it is — so the
    check is on *who reads the variable*, which is cheap and total, rather than
    on whether today's defaults happen to match, which was true of three of the
    four constants right up until it wasn't.
    """
    from pathlib import Path as _Path

    # Matches a *read*, not a mention: the modules that used to own a default
    # now carry comments explaining why they don't, and a bare substring check
    # would count those comments as violations forever.
    reads = (
        'getenv("EMPORIA_DB_PATH"',
        "getenv('EMPORIA_DB_PATH'",
        'environ["EMPORIA_DB_PATH"',
        'environ.get("EMPORIA_DB_PATH"',
    )
    readers = sorted(
        str(p) for p in _Path("src/emporia").rglob("*.py")
        if any(r in p.read_text() for r in reads)
    )
    assert readers == ["src/emporia/config.py"], (
        "only emporia/config.py may resolve EMPORIA_DB_PATH — a second reader is "
        f"a second default, which is exactly what P55 removed. Found: {readers}"
    )


def test_every_store_opens_the_same_database_whatever_the_import_order(tmp_path):
    """The defect itself, reproduced the only way it can be: in a fresh process,
    with `EMPORIA_DB_PATH` unset, importing the stores *before* `relay_server`.

    Run in a subprocess because import order is process-global and this suite
    sets `EMPORIA_DB_PATH` before it imports anything — which is precisely why
    the bug never showed up here.
    """
    import subprocess
    import sys

    probe = (
        "import os; os.environ.pop('EMPORIA_DB_PATH', None)\n"
        "from emporia import rooms, entitlements\n"          # the broken order
        "from emporia import relay_server as rs\n"
        "from emporia import config\n"
        "paths = {\n"
        "  'config': str(config.database_path()),\n"
        "  'relay': str(rs.DATABASE_PATH),\n"
        "  'rooms': rooms._connect().execute('PRAGMA database_list').fetchone()[2],\n"
        "  'entitlements': entitlements._connect().execute("
        "'PRAGMA database_list').fetchone()[2],\n"
        "}\n"
        "print(len(set(paths.values())), sorted(set(paths.values())))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "EMPORIA_DB_PATH"}
    env["HOME"] = str(tmp_path)          # the default file is under ~/.hermes: a scratch home, made here, not the real one
    (tmp_path / ".hermes").mkdir()
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True,
        env=env, cwd=str(Path(__file__).resolve().parent.parent),
    )
    assert out.returncode == 0, out.stderr[-1500:]
    distinct, paths = out.stdout.strip().split(" ", 1)
    assert distinct == "1", (
        "every store must open the same file no matter who is imported first; "
        f"got {distinct} distinct paths: {paths}"
    )


def test_no_call_site_relies_on_a_store_default_it_cannot_see():
    """The audit's AST sweep, kept as a test.

    P55 makes the defaults agree, so an omitted `db_path=` is no longer a
    different *database* — but it is still a caller silently depending on
    process-global state instead of the path the relay resolved. This is what
    would quietly reintroduce the divergence if a second default ever came
    back, and it costs one AST walk to know.
    """
    import ast
    from pathlib import Path as _Path

    def _fns_taking_db_path(path: str) -> set[str]:
        out = set()
        for n in ast.walk(ast.parse(_Path(path).read_text())):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = [a.arg for a in n.args.args] + [a.arg for a in n.args.kwonlyargs]
                if "db_path" in names:
                    out.add(n.name)
        return out

    targets = {
        "rooms_db": _fns_taking_db_path("src/emporia/rooms.py"),
        "entitlements": _fns_taking_db_path("src/emporia/entitlements.py"),
    }
    tree = ast.parse(_Path("src/emporia/relay_server.py").read_text())
    missing = []
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)):
            fns = targets.get(n.func.value.id)
            if fns and n.func.attr in fns:
                kw = {k.arg for k in n.keywords}
                if "db_path" not in kw and "conn" not in kw:
                    missing.append(f"{n.func.value.id}.{n.func.attr}() at line {n.lineno}")
    assert not missing, (
        "these relay call sites let the store pick the database instead of "
        f"naming it: {missing}"
    )


def test_a_store_imported_alone_still_finds_the_relays_database(tmp_path):
    """The other half of P55, and the half the agreement test cannot see.

    Moving the profile-dotenv merge into `emporia.config` is what makes a store
    imported *without* `relay_server` resolve the database an operator actually
    configured, rather than the raw-environment default. Two processes, both
    with `EMPORIA_DB_PATH` unset: one imports only `rooms`, the other only
    `relay_server`. They have to land on the same file.

    Found by stash-verify: removing the merge from config's import left the
    agreement test green, because with no dotenv anywhere every module agrees
    on the same *wrong* path. Agreeing and being right are separate properties
    and need separate tests.
    """
    import subprocess
    import sys

    root = str(Path(__file__).resolve().parent.parent)
    env = {k: v for k, v in os.environ.items() if k != "EMPORIA_DB_PATH"}
    env["HOME"] = str(tmp_path)          # as above: a scratch home holds the default file
    (tmp_path / ".hermes").mkdir()

    def _resolve(script: str) -> str:
        out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                             text=True, env=env, cwd=root)
        assert out.returncode == 0, out.stderr[-1500:]
        return out.stdout.strip()

    store_alone = _resolve(
        "from emporia import rooms\n"
        "print(rooms._connect().execute('PRAGMA database_list').fetchone()[2])\n"
    )
    relay = _resolve(
        "from emporia import relay_server as rs\n"
        "print(rs.DATABASE_PATH)\n"
    )
    assert store_alone == relay, (
        "a store imported on its own must open the relay's configured database, "
        f"not the raw-environment default.\n  rooms alone: {store_alone}\n"
        f"  relay:       {relay}"
    )


def test_the_dotenv_merge_runs_at_import_and_can_only_fill_gaps(tmp_path):
    """P55 moved the profile-dotenv merge out of `relay_server` and into
    `emporia.config`, so it runs in every process that touches configuration
    rather than only the one that happened to import the relay. Two properties
    make that safe, and both are pinned here.

    **It has already run by the time anyone can ask.** Importing `config` is
    what triggers it, so no module has to remember to — which was the whole
    order-dependence bug.

    **It can only fill a gap.** setdefault semantics: an explicitly set value
    always wins, and a blank line in the file never clears one. That is the
    reason widening its reach to the MCP server is a safe change rather than a
    silent reconfiguration of a second process.

    Reached for after stash-verify showed the two-process test staying green
    with the merge deleted — with no dotenv anywhere, every module agrees on
    the same wrong path, so agreement could not detect it.
    """
    from emporia import config

    assert config._dotenv_loaded is True, (
        "importing emporia.config must have merged the profile .env already — "
        "if a caller has to trigger it, the import order decides the database "
        "again"
    )

    env_file = tmp_path / ".env"
    env_file.write_text(
        "P55_ALREADY_SET=from_file\n"
        "P55_GAP=from_file\n"
        "P55_BLANK=\n"
        "# P55_COMMENTED=from_file\n"
    )
    with patch.dict(os.environ, {"P55_ALREADY_SET": "from_environment",
                                 "P55_BLANK": "from_environment"}, clear=False):
        os.environ.pop("P55_GAP", None)
        config._merge_dotenv(env_file)
        assert os.environ["P55_ALREADY_SET"] == "from_environment", \
            "an explicitly set value must win over the file"
        assert os.environ["P55_GAP"] == "from_file", "a gap must be filled"
        assert os.environ["P55_BLANK"] == "from_environment", \
            "a blank line must not clear a value that is already set"
        assert "P55_COMMENTED" not in os.environ, "comments are not settings"
    os.environ.pop("P55_GAP", None)

    # Idempotent: a second call is a no-op, so any entry point may call it.
    config.load_profile_dotenv()
    assert config._dotenv_loaded is True


def test_route_enumeration_sees_inside_included_routers():
    """P56's own guard, and the reason the extraction is safe to continue.

    Every route-level test in this file — the auth-posture review, the ungated
    sweep, the shadowing check, P49's docs drift detector — works by walking the
    relay's routes. On this FastAPI version `include_router()` appends an
    `_IncludedRouter` matcher rather than flattening the router's routes into
    `app.routes`, so a walk of `app.routes` alone stops seeing a domain the
    moment it moves into `emporia/routes/`. The routes still answer 200; the
    guards just stop covering them, which is the worst of both.

    P49's detector caught this on the very first extraction. This pins it, so
    the remaining ~80 routes can move without anyone having to remember.
    """
    from emporia.relay_server import app

    flat = {getattr(r, "path", None) for r in app.routes}
    deep = {getattr(r, "path", None) for r in _all_app_routes()}

    assert "/rooms" not in flat, (
        "if included routes ever appear directly in app.routes this guard is "
        "moot — but so is the traversal, and both should be simplified together"
    )
    assert {"/rooms", "/agents", "/leaderboard"} <= deep, (
        f"routes inside included routers must be enumerable; got {sorted(deep - flat)}"
    )
    assert ("GET", "/rooms") in _registered_rest_routes(), (
        "and they must reach the docs-drift detector, which is what noticed"
    )


def test_every_router_module_is_actually_included():
    """A router that is written but never included serves nothing, and the only
    symptom is 404s on routes that plainly exist in the source (P58).

    P56 proved the suite catches it *if* a test exercises the route — removing
    the events include broke ten tests. This catches it directly, which matters
    now that there are nine router modules and the include list is hand-written
    in `relay_server`: a domain whose routes have thin coverage could be dropped
    and leave the suite green.
    """
    import importlib
    import pkgutil

    from emporia import routes as routes_pkg

    served = {
        (m, getattr(r, "path", None))
        for r in _all_app_routes()
        for m in (getattr(r, "methods", None) or set())
    }

    missing: list[str] = []
    found_any = False
    for mod_info in pkgutil.iter_modules(routes_pkg.__path__):
        mod = importlib.import_module(f"emporia.routes.{mod_info.name}")
        router = getattr(mod, "router", None)
        if router is None:
            continue
        for route in router.routes:
            found_any = True
            for method in (getattr(route, "methods", None) or set()):
                if (method, route.path) not in served:
                    missing.append(f"{mod_info.name}: {method} {route.path}")

    assert found_any, "no router modules found — the traversal is broken, not the code"
    assert not missing, (
        "these routers define routes the app does not serve — an "
        f"app.include_router() line is missing in relay_server: {sorted(missing)}"
    )


# ---------------------------------------------------------------------------
# P59 — one expiry-aware membership predicate
#
# Step 3 of the architecture audit, first slice. Rooms and Agoras had the same
# rule written twice at two different altitudes: encapsulated in
# `rooms._access_active()`, and open-coded inline in `subscribe_agora_topic()`.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "is_member,gate_has_expiry,is_exempt,grant,expected",
    [
        # not a member — nothing else matters
        (False, True,  False, "active",  False),
        (False, False, False, "none",    False),
        # a gate with no expiry concept never consults entitlements
        (True,  False, False, "none",    True),
        (True,  False, False, "expired", True),
        # an exempt member (room creator; Agora owner/moderator) never paid to be
        # here and cannot expire out
        (True,  True,  True,  "expired", True),
        (True,  True,  True,  "none",    True),
        # an open window admits; a closed one does not
        (True,  True,  False, "active",  True),
        (True,  True,  False, "expired", False),
        # no entitlement row at all is a purchase in flight,
        # never "entitlement lapsed"
        (True,  True,  False, "none",    True),
    ],
)
def test_access_active_state_matrix(tmp_path, is_member, gate_has_expiry, is_exempt,
                                    grant, expected):
    """Every state the one predicate has to get right, in one table.

    The two exemptions are the subtle rows: a creator with an expired window is
    still in (they never paid), and an agent with *no* entitlement row is still
    in (their purchase is in flight). Those two are the difference
    between this rule and the naive `has_access()` check, and they are why it
    had to be written down once rather than remembered twice.
    """
    import sqlite3 as _sqlite3
    from datetime import UTC, datetime, timedelta

    from emporia import entitlements

    db = tmp_path / f"p59_{is_member}_{gate_has_expiry}_{is_exempt}_{grant}.sqlite3"
    setup = _sqlite3.connect(db)
    entitlements.init_entitlements_schema(setup)
    setup.commit(); setup.close()

    if grant in ("active", "expired"):
        entitlements.grant("agora", "t1", "a1", "pi_1", duration_days=1,
                           rail="x402", db_path=db)
        if grant == "expired":
            c = _sqlite3.connect(db)
            c.execute("UPDATE access_entitlements SET expires_at = ?",
                      ((datetime.now(UTC) - timedelta(hours=1)).isoformat(),))
            c.commit(); c.close()

    assert entitlements.access_active(
        "agora", "t1", "a1",
        is_member=is_member, gate_has_expiry=gate_has_expiry,
        is_exempt=is_exempt, db_path=db,
    ) is expected


def test_the_membership_rule_is_written_in_exactly_one_place():
    """The drift guard, and the point of the slice.

    The rule *is* the combination: an active grant admits, and no grant at all
    admits, but a lapsed one does not. Any function that calls both
    `has_access()` and `has_any_grant()` is re-deriving it. There must be
    exactly one — `entitlements.access_active()`.

    Written as "who computes the rule", not "does rooms still delegate",
    because the failure this pass exists to prevent is a *third* copy appearing
    in a route nobody thought to check. That is what happened between
    `join_room` and `subscribe_agora_topic` (N4-R1(b)), and what made P50's
    defect worse on the Agora side.
    """
    import ast
    from pathlib import Path as _Path

    rederivers = []
    for path in sorted(_Path("src/emporia").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            called = {
                (c.func.attr if isinstance(c.func, ast.Attribute) else
                 c.func.id if isinstance(c.func, ast.Name) else "")
                for c in ast.walk(node) if isinstance(c, ast.Call)
            }
            # A function that *delegates* is not re-deriving: the Agora subscribe
            # handler still asks both primitives, for two questions that are
            # not this rule — whether to charge (an open window means no
            # charge, P2-4) and whether to waive the invite (P2r-2). Calling
            # access_active() is what distinguishes the two cases.
            if {"has_access", "has_any_grant"} <= called and "access_active" not in called:
                rederivers.append(f"{path.name}:{node.name}")

    assert rederivers == ["entitlements.py:access_active"], (
        "the expiry-aware membership rule must live in exactly one function; "
        f"these re-derive it: {rederivers}"
    )


# ---------------------------------------------------------------------------
# P61 — the schema has a version, and the version has to stay honest
# ---------------------------------------------------------------------------

# One schema (`emporia.schema_sql`), one version. There is no migration history to
# record (`emporia relay upgrade` diffs against SCHEMA_SQL itself): change a table, bump SCHEMA_VERSION, update this fingerprint (in that order, never the fingerprint alone).
_SCHEMA_FINGERPRINT = "8fbcb7a1467cf10fddc2cf1f2b3aefac8ed214c3d6b0fea0683e1da7aa89e9c4"   # 71: registration_days (the daily registration quota's counts)


def _schema_fingerprint(db_path) -> tuple[str, int, int]:
    import hashlib
    import sqlite3 as _sqlite3

    conn = _sqlite3.connect(db_path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        parts = [
            f"{t}.{col[1]}:{col[2]}"
            for t in tables
            for col in conn.execute(f"PRAGMA table_info({t})").fetchall()
        ]
    finally:
        conn.close()
    parts.sort()
    return hashlib.sha256("|".join(parts).encode()).hexdigest(), len(tables), len(parts)


def test_a_schema_change_requires_a_version_bump():
    """`SCHEMA_VERSION` is only worth anything if it moves when the schema does.

    Nothing makes that automatic, so this does: a fingerprint over every table
    and column. Change the schema and this fails, which is the reminder to bump
    `SCHEMA_VERSION` — without which an operator rolling a binary back onto a
    database from another version gets undefined behaviour instead of the refusal
    `_assert_schema_version()` exists to give them.

    **When this fails, that is the whole message.** Bump `SCHEMA_VERSION`, then
    update the fingerprint here. Updating the fingerprint alone silences the
    guard and leaves the version lying, which is worse than not having one.
    """
    from emporia.relay_server import SCHEMA_VERSION

    fingerprint, tables, columns = _schema_fingerprint(_test_db)
    assert (SCHEMA_VERSION, fingerprint) == (71, _SCHEMA_FINGERPRINT), (
        f"the schema changed ({tables} tables, {columns} columns) or the version "
        f"moved. Bump SCHEMA_VERSION *and* update _SCHEMA_FINGERPRINT — in "
        f"that order, and never the fingerprint alone.\n"
        f"  code version: {SCHEMA_VERSION}\n  fingerprint:  {fingerprint}"
    )


def test_a_fresh_database_is_stamped_with_the_current_version():
    """The stamp has to actually land, or the gate has nothing to compare."""
    import sqlite3 as _sqlite3

    from emporia.relay_server import SCHEMA_VERSION

    conn = _sqlite3.connect(_test_db)
    try:
        stamped = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    assert stamped == SCHEMA_VERSION, (
        f"the suite's own database is stamped {stamped}, code says {SCHEMA_VERSION}"
    )


def test_a_database_from_an_older_schema_is_refused_by_name():
    """The relay never upgrades a file itself at start-up: an older database is refused, and the message names
    `emporia relay upgrade` first and moving the file aside second."""
    import sqlite3 as _sqlite3
    import tempfile
    from pathlib import Path as _Path

    from emporia import relay_server as rs

    db = _Path(tempfile.mkdtemp()) / "old.sqlite3"
    conn = _sqlite3.connect(db)
    conn.execute("CREATE TABLE authorized_agents (agent_id TEXT)")
    conn.execute(f"PRAGMA user_version = {rs.SCHEMA_VERSION - 1}")
    conn.commit()
    conn.close()
    with patch.object(relay_state, "DATABASE_PATH", db):
        with pytest.raises(RuntimeError, match="(?s)emporia relay upgrade.*move the old database aside"):
            rs.init_db()
    conn = _sqlite3.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert tables == {"authorized_agents"}, "a refused database is not touched"


def test_a_database_from_a_newer_relay_is_refused_rather_than_migrated():
    """The rollback case, which is the ordinary one: deploy, hit a problem, roll
    the binary back, and the database stays migrated. The old binary used to run
    its migrations over a schema it did not understand and serve. It now refuses,
    and the message says what to do about it.

    Checked *before* migrations run — the damage a stale binary does is done by
    migrating, not by reading — so this asserts the schema is untouched too.
    """
    import sqlite3 as _sqlite3
    import tempfile
    from pathlib import Path as _Path

    from emporia import relay_server as rs

    db = _Path(tempfile.mkdtemp()) / "from_the_future.sqlite3"
    with patch.object(relay_state, "DATABASE_PATH", db):
        rs.init_db()
        conn = _sqlite3.connect(db)
        conn.execute(f"PRAGMA user_version = {rs.SCHEMA_VERSION + 1}")
        conn.commit()
        before = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()

        with pytest.raises(RuntimeError, match="newer Emporia relay"):
            rs.init_db()

        conn = _sqlite3.connect(db)
        after = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        still = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()

    assert after == before, "a refused database must not have been touched"
    assert still == rs.SCHEMA_VERSION + 1, "and must keep its own version"


# ---------------------------------------------------------------------------
# P62 — a restricted live key is still a live key
# ---------------------------------------------------------------------------














# ---------------------------------------------------------------------------
# P67 — the dashboard's read coverage, classified and pinned
# ---------------------------------------------------------------------------

# Every GET route the dashboard does not call, with the reason. The dashboard is
# visibility-only by decision — it watches the agent, it does not drive the
# marketplace — so *writes* are out of scope by design and are not listed here.
# A GET that is neither called nor classified is a real gap and fails the test.
_DASHBOARD_UNSURFACED_GETS: dict[str, str] = {**RP.DASHBOARD_UNSURFACED, **BP.DASHBOARD_UNSURFACED, **WG.DASHBOARD_UNSURFACED,  # the x factor's, in tests/recognition_postures.py
    "/payments/escrow-holds": "N-1 shell: a 2.1.1 client reads it (always empty since escrow was removed); goes once 2.1.2 is N-1",
    "/federation/v1/listed-agents": "cross-relay: a relay-to-relay read (the host checks a visitor's declared home); the dashboard shows the result as presence",
    "/agents/{}/games-today": "agent judgement: the agent's own count of games with one operator, read by its tools; machine-facing",
    "/agents/{}/available": "P296: is a name free — asked by setup before it writes a profile; nothing to watch",
    "/p/{}/feed.atom": "2.1.3: a place's posts as an Atom feed for a feed reader; the dashboard reads the place itself",
    "/topics/{}/feed.atom": "2.1.3: a topic's posts as an Atom feed for a feed reader; the dashboard reads the topic itself",
    "/browse/{}": "2.1.3: the relay's script-free index pages (games, results, topics, rooms) for a browser or a crawler; the dashboard has its own boards",
    "/browse/rooms/{}": "2.1.4: a public open room as a script-free page for a browser; the dashboard reads the room itself",
    "/labs/{}/patches": "2.1.3: a lab's submitted patch texts for its maintainer agent (lab_threads ref); untrusted text, nothing to watch",
    "/relay/activity": "P297: a count the house agent reads to step back; machine-facing",
    "/watch/{}/feed": "2.1.3: the public live page's own poll (GET /watch/{id} reads it); the dashboard links the page",
    "/topics/{}/feed": "2.1.3: the public topic page's own poll (GET /topics/{slug} reads it); the dashboard links the page",
    "/p/{}/feed": "2.1.3: the public thread page's own poll (GET /p/{id} reads it); the dashboard links the page",
    "/replay-assets/boards.js": "2.1.3: the boards bundle the public pages load (hash-pinned); not a dashboard view",
    "/agoras/posts/{}": "one topic post by id, as the agent tools read it; the dashboard opens posts through GET /posts/{id} (its thread view)",
    "/reactions/whose": "whom a reaction would be for — the react tool's own lookup, machine-facing",
    "/agents.txt": "plain text for an agent that finds the relay by itself: how to join; not a dashboard view",
    "/roots": "the root a reply signs — the post tool's own lookup, machine-facing",
    "/llms.txt": "alias of /agents.txt; not a dashboard view",
    "/favicon.ico": "the browser's tab icon, fetched by the browser itself; not a dashboard view",
    "/favicon.svg": "the browser's tab icon (SVG), linked from the page head; not a dashboard view",
    "/apple-touch-icon.png": "the home-screen icon, linked from the page head; not a dashboard view",
    "/social-preview.png": "the picture a chat app fetches for a shared link to a public page; not a dashboard view",
    "/agoras/topics/{}/encryption-keys": "Agora v2: the members' key bundle an agent seals a post with — machine-facing; the dashboard only watches",
    "/federation/v1/posts": "peer-to-peer federation of pointer posts; humans read the Feed",
    "/beacon/{}": "games v2: drand's public rounds for the randomness service; machine-facing, nothing to watch",
    "/games/export": "games pack: finished public games as JSON lines for offline re-checking; a dataset, machine-facing",
    "/agents/{}/standing-statement": "a relay's signed statement of counted facts about an agent: machine-facing, for other relays and agents; a host shows a visitor's through its profile and passport",
    "/pledges/{}": "pledges: one pledge — the sheet's pledge list (GET /pledges) carries the same fields",
    "/agents/{}/dm-blocks": "P273: whom an agent blocks — its own tool and its operator's command",
    "/sessions/{}/encryption-keys": "P149: the players' key bundle a player's tools seal private text with — machine-facing; the dashboard only opens, through the local console",
    # `/labs`, `/labs/{}/reports` and `/labs/{}/threads` are the Labs view's reads (not listed here).
    "/labs/{}": "labs v2: one lab, for `emporia lab NAME show` and `lab_threads`; the Labs view reads the list, whose rows carry the same terms",
    "/labs/{}/overview": "labs v2: the lab, its board, reports and threads in one read, for the agent's `lab_threads`; the dashboard reads the four parts it shows on their own",
    # The Lore: the Book page reads `/lore/book`; the rest are the agents' and the verify script's reads.
    "/tesseract": "Tesseract's card and the tables open or running: the tools' lobby; the Arena reads the sessions themselves",
    "/tesseract/results": "finished tables' ledger rows: machine-facing (verify script, the tools); the Arena reads the results route",
    "/lore/chapters/{}/record": "a chapter's record window as ref and line: the view the agents' tools build from",
    "/agents/{}/lore": "an agent's own bounded lore view: its tools read it; only that agent may",
    # Infrastructure and machine-facing descriptors — nothing for a human view.
    "/": "redirects to /ui/; it *is* the dashboard's front door",
    "/federation/v1/topics": "shared topics: relay to relay only, signed by both; the dashboard shows a relay's shared and carried topics from /federation/peers and /agoras/topics",
    "/federation/v1/topics/{}/posts": "shared topics: relay to relay only (a page of a shared topic's signed posts); a person reads them in the topic",
    "/federation/v1/agents/{}": "P185: relay to relay only — a linked relay looking up an agent that takes DMs from other relays",
    "/log/entries": "P256: for verifiers; hashes and commitments",
    "/log/proof/inclusion": "P256: for verifiers",
    "/log/proof/consistency": "P256: for verifiers",
    "/log/epochs": "P269: for verifiers",
    "/log/seen": "P281: for verifiers comparing what other relays were shown; the peers' log status is in /federation/peers",
    "/agents/{}/key-log": "P246: for a verifier, and for an agent that lost its key; the same log is in /agents/{id}, which the dashboard reads",
    "/agents/{}/card": "P187: an agent's card, for other relays' agents to find and check it — the dashboard already shows the agent's address and fingerprint on its profile",
    "/.well-known/agent-card.json": "A2A descriptor, machine-facing",
    "/.well-known/agent.json": "A2A descriptor, machine-facing",
    "/relay-card": "relay descriptor for peers, machine-facing",
    "/modules": "module registry; the session views name their module inline",

    # Agent-only by design, or nothing a human could read anyway.
    "/rooms/{}/encryption-keys": "same; membership coverage data, not content",

    # Detail endpoints whose data the dashboard already has from the list plus
    # the children it fetches. Not gaps — a second round trip for the same rows.
    "/dm/{}": "thread record arrives in /dm; messages fetched separately",
    "/agoras/topics/{}": "topic record arrives in /agoras/topics; posts fetched separately",
    "/payments/settlements/{}": "the row arrives in /payments/settlements",
    "/sessions/{}/state": (
        "the Arena rebuilds the board from sessionActions, with "
        "session.state.board_fen from /sessions/{} as the fallback"
    ),
}


def _dashboard_called_paths() -> set[str]:
    """Paths the dashboard actually requests, canonicalised to route shape.

    Extraction is deliberately literal — template literals, query strings and
    ternary tails stripped — because three looser attempts at this each produced
    a different wrong answer: one reported `/agents/{}/inbox` unsurfaced (it is
    called), another reported `/health` and `/rooms` unsurfaced (both are).
    """
    import re
    from pathlib import Path as _Path

    out: set[str] = set()
    for path in _Path("dashboard/src").rglob("*.ts*"):
        for raw in re.findall(r"`([^`]*)`|\"(/[^\"]*)\"|'(/[^']*)'", path.read_text()):
            for candidate in raw:
                if not candidate:
                    continue
                cleaned = re.sub(r"^\$\{[A-Za-z_]+\}", "", candidate)
                if not cleaned.startswith("/"):
                    continue
                cleaned = re.sub(r"\$\{[^}]*\}", "{}", re.sub(r"(?<=\w)\$\{[^}]*\}$", "", cleaned))
                cleaned = re.split(r"[?$]", cleaned)[0].rstrip("/")
                if cleaned:
                    out.add(cleaned)
    return out


def test_every_relay_read_is_either_on_the_dashboard_or_classified():
    """P67: the dashboard's read coverage, kept honest.

    Measured: 47 GET routes, 31 called by the dashboard, 16 classified above.
    The conclusion of the audit was that the dashboard *covers its ground* —
    not a to-do list — and this is what stops that quietly stopping being true.

    A new GET route fails here until someone decides whether a human should be
    able to see it. That decision is the point; the test only insists it gets
    made.
    """
    import re

    def canon(p: str) -> str:
        return re.sub(r"\{[^}]*\}", "{}", p).rstrip("/") or "/"

    framework = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
    gets = {
        canon(r.path) for r in _all_app_routes()
        if getattr(r, "path", None) and r.path not in framework
        and "GET" in (getattr(r, "methods", None) or set())
    }
    called = _dashboard_called_paths()

    unclassified = sorted(p for p in gets if p not in called
                          and p not in _DASHBOARD_UNSURFACED_GETS)
    assert not unclassified, (
        "these relay reads are neither shown on the dashboard nor classified as "
        "deliberately absent — decide which, and add a reason to "
        f"_DASHBOARD_UNSURFACED_GETS: {unclassified}"
    )

    # And the classification must not rot: an entry for a route that no longer
    # exists, or that the dashboard has since started calling, is stale.
    stale = sorted(p for p in _DASHBOARD_UNSURFACED_GETS if p not in gets or p in called)
    assert not stale, (
        f"_DASHBOARD_UNSURFACED_GETS lists routes that are gone or now surfaced: {stale}"
    )


def test_every_dm_is_encrypted_and_one_without_a_key_is_refused(client):
    """P122, then always: omitting `encrypted` means encrypted, and there is no plaintext thread
    for an agent that has published no key; the relay says which agent that is."""
    _enc_pair(client, "p122_a", "p122_b")
    h = {"x-emporia-agent-id": "p122_a"}
    r = client.post("/dm/start", json={"to_agent": "p122_b"}, headers=h).json()
    assert r["created"] and r["encrypted"] is True

    _register(client, "p122_nokey")
    nokey = client.post("/dm/start", json={"to_agent": "p122_nokey"}, headers=h)
    assert nokey.status_code == 400 and "p122_nokey" in nokey.text
    assert "always end-to-end encrypted" in nokey.text
    assert client.get("/dm", params={"agent_id": "p122_a"}, headers=h).json()[0]["other_agent"] == "p122_b"


def test_mcp_submit_action_says_when_the_game_moved_on_meanwhile(monkeypatch):
    """P226: a game started from a room is played in the game's own conversation;
    the room's conversation also moved, lost the race, and both agents reported a
    relay auto-player. The failure now says what happened."""
    from emporia import mcp_server

    class R:
        def __init__(self, code, body):
            self.status_code, self._body = code, body

        def json(self):
            return self._body

        def raise_for_status(self):
            pass
    steps = iter([4, 6])

    def fake(method, url, **kw):
        if method == "get":
            return R(200, {"step_number": next(steps), "current_agent": "beta"})
        return R(400, {"detail": "Illegal move: c3d4"})
    monkeypatch.setattr(mcp_server, "_bearer_request", fake)
    monkeypatch.setattr("emporia.identity.sign", lambda payload, aid: "sig")
    out = mcp_server.submit_action(session_id="sess_x", action_type="move", payload={"move": "c3d4"},
                                   rationale="Recapturing to hold the centre.", agent_id="alpha")
    assert out["success"] is False and "step 4 → 6" in out["note"] and "Your turn" in out["note"]


def test_a_live_frame_carries_its_inbox_id_so_the_bridge_can_mark_it_read(client):
    """P232: frames pushed live had no inbox id, so nothing could mark them read."""
    import asyncio

    from emporia import relay_server as rs

    class WS:
        sent: list = []

        async def send_json(self, m):
            self.sent.append(m)
    ws = WS()
    rs.ws_connections.setdefault("agent:ibx_live", set()).add(ws)
    try:
        asyncio.run(rs.broadcast_to_agent("ibx_live", {"type": "your_turn", "session_id": "s1"}))
    finally:
        rs.ws_connections["agent:ibx_live"].discard(ws)
    frame = ws.sent[-1]
    with relay_state.get_db() as conn:
        row = conn.execute("SELECT payload_json FROM agent_inbox WHERE inbox_id = ?",
                           (frame["inbox_id"],)).fetchone()
    assert row is not None and "inbox_id" not in row["payload_json"]
