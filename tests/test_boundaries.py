"""Boundaries of the modular monolith: the context map, the verifier kernel and the client/relay split (S0).

Static: every module under `src/emporia` and `hermes_plugin/emporia` is parsed (AST), never imported. The map is data,
`tests/fixtures/contexts.json`: each module's context, the verifier kernel, the relay-only and client-only sides, and
each table's owning context.

Blocking (security properties, decision D1 of the 12-10 master plan):
- every module is in the map, under one context, and every name in the map is a module that exists;
- R1, kernel purity: a kernel module imports the standard library, crypto libraries and other kernel modules only. It
  imports no I/O library (sqlite3, httpx, requests, socket, asyncio, fastapi, starlette ...), no relay or client host
  (`relay_server`, `mcp_server`) and no module outside the kernel, and it reads neither `os.environ` nor the clock;
- R2: client code (tools, SDK, CLI, plugin, bridge, console) and relay code (the hub, routes, relay services) never
  import each other.
Both hold today's violations in `tests/fixtures/boundaries_baseline.json`, keyed `file: what` with the lines it was
seen on. The baseline only shrinks: a new key, or a key seen more often than recorded, fails.

Report-only ratchets (guidelines, never a failure; a growth shows as a `BoundaryGuide` warning):
- R3, hub reach: the modules that import `relay_server` and their `rs.` uses;
- R4, a private (`_x`) name imported from a module of another context;
- R5, SQL (`FROM/INTO/UPDATE/JOIN <table>`) on a table another context owns.

To record after a change: `python tests/test_boundaries.py --update` (or `EMPORIA_RECORD_BOUNDARIES=1` with the
suite). It records the ratchets as they are and only ever removes or lowers a blocking entry; a new blocking entry is
a hand edit of the JSON, so it is seen in review. `--init` records everything from scratch (the first recording).
"""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).with_name("fixtures")
CONTEXTS = FIXTURES / "contexts.json"
BASELINE = FIXTURES / "boundaries_baseline.json"
PY_ROOTS = ("src/emporia", "hermes_plugin/emporia")
SKIP_PARTS = {"__pycache__", "node_modules", "dist"}
RECORD = bool(os.environ.get("EMPORIA_RECORD_BOUNDARIES"))

#: Libraries that do I/O (a database, the network, sockets, an event loop, a web framework, a process).
IO_MODULES = ("sqlite3", "httpx", "requests", "socket", "asyncio", "fastapi", "starlette", "aiohttp", "websockets",
              "urllib.request", "http.client", "subprocess", "uvicorn", "web3")
HUB = "emporia.relay_server"
HOSTS = (HUB, "emporia.mcp_server")
CLOCK_ATTRS = {"time": {"time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "sleep"},
               "datetime": {"now", "utcnow", "today"}, "date": {"today"}}
ENV_ATTRS = {"environ", "getenv", "putenv"}
SQL = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+([a-z_][a-z0-9_]*)\b")


# ── the files and the map ────────────────────────────────────────────────────────────────────────────────────────
def module_files() -> list[str]:
    out = []
    for root in PY_ROOTS:
        for p in (ROOT / root).rglob("*.py"):
            rel = p.relative_to(ROOT).as_posix()
            if not SKIP_PARTS & set(rel.split("/")[:-1]):
                out.append(rel)
    return sorted(out)


def dotted(rel: str) -> str:
    """`src/emporia/routes/dm.py` -> `emporia.routes.dm`; a package's `__init__.py` -> the package."""
    parts = rel.removeprefix("src/").removesuffix(".py").split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


@functools.lru_cache(maxsize=1)
def modules() -> dict[str, str]:
    """Dotted module name -> file."""
    return {dotted(rel): rel for rel in module_files()}


@functools.lru_cache(maxsize=1)
def context_map() -> dict:
    return json.loads(CONTEXTS.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def context_of() -> dict[str, str]:
    """File -> context (the first context that lists it; a second listing is a map error, see the test)."""
    out: dict[str, str] = {}
    for ctx, entry in context_map()["contexts"].items():
        for rel in entry["files"]:
            out.setdefault(rel, ctx)
    return out


def kernel() -> set[str]:
    return set(context_map()["kernel"]["files"])


def side_of(rel: str) -> str:
    """`relay`, `client` or `shared`. A side entry is a file, or a folder when it ends in `/`."""
    for side in ("relay", "client"):
        for entry in context_map()["sides"][side]:
            if rel == entry or (entry.endswith("/") and rel.startswith(entry)):
                return side
    return "shared"


# ── one file, read once ──────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Scan:
    imports: list[tuple[int, str, str | None]] = field(default_factory=list)  # (line, module, name or None)
    env: list[tuple[int, str]] = field(default_factory=list)
    clock: list[tuple[int, str]] = field(default_factory=list)
    hub_uses: int = 0
    sql: list[tuple[int, str]] = field(default_factory=list)  # (line, table)


def _package(rel: str) -> str:
    name = dotted(rel)
    return name if rel.endswith("/__init__.py") else name.rpartition(".")[0]


def _from_base(rel: str, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    pkg = _package(rel).split(".")
    pkg = pkg[: len(pkg) - (node.level - 1)]
    return ".".join(pkg + ([node.module] if node.module else []))


def _imports(rel: str, tree: ast.AST) -> list[tuple[int, str, str | None, str]]:
    """(line, module, imported name or None, local name) for every import, at any depth. `from pkg import mod` is the
    module `pkg.mod`; `from mod import x` is the name `x` of `mod`."""
    known = modules()
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name, None, a.asname or a.name.split(".")[0]) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = _from_base(rel, node)
            for a in node.names:
                sub = f"{base}.{a.name}"
                local = a.asname or a.name
                is_module = sub in known or sub in HOSTS or sub in IO_MODULES
                out.append((node.lineno, sub, None, local) if is_module else (node.lineno, base, a.name, local))
    return out


def _attr_chain(node: ast.Attribute) -> tuple[str, str] | None:
    """`time.time` -> ("time", "time"); `datetime.datetime.now` -> ("datetime", "now")."""
    v = node.value
    if isinstance(v, ast.Name):
        return v.id, node.attr
    if isinstance(v, ast.Attribute):
        return v.attr, node.attr
    return None


def _reads(tree: ast.AST, from_time: dict[str, str], from_os: set[str], hub_aliases: set[str], scan: Scan) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            pair = _attr_chain(node)
            if pair and pair[0] == "os" and pair[1] in ENV_ATTRS:
                scan.env.append((node.lineno, f"os.{pair[1]}"))
            elif pair and pair[1] in CLOCK_ATTRS.get(pair[0], ()):
                scan.clock.append((node.lineno, f"{pair[0]}.{pair[1]}"))
            if isinstance(node.value, ast.Name) and node.value.id in hub_aliases:
                scan.hub_uses += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in from_os:
                scan.env.append((node.lineno, f"os.{node.id}"))
            elif node.id in from_time:
                scan.clock.append((node.lineno, f"time.{from_time[node.id]}"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            scan.sql += [(node.lineno, m) for m in SQL.findall(node.value)]


@functools.cache
def scan(rel: str) -> Scan:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
    out = Scan()
    from_time: dict[str, str] = {}
    from_os: set[str] = set()
    hub_aliases: set[str] = set()
    for line, module, name, local in _imports(rel, tree):
        out.imports.append((line, module, name))
        if module == "time" and name in CLOCK_ATTRS["time"]:
            from_time[local] = name
        elif module == "os" and name in ENV_ATTRS:
            from_os.add(local)
        elif module == HUB and name is None and local != "emporia":
            hub_aliases.add(local)
    _reads(tree, from_time, from_os, hub_aliases, out)
    return out


def _file_of(module: str) -> str | None:
    return modules().get(module)


# ── R1: kernel purity ────────────────────────────────────────────────────────────────────────────────────────────
def _io_library(module: str, name: str | None) -> str | None:
    for full in (module, f"{module}.{name}" if name else module):
        for lib in IO_MODULES:
            if full == lib or full.startswith(lib + "."):
                return lib
    return None


def kernel_violations() -> dict[str, list[int]]:
    """`file: what` -> the lines it is seen on, for every kernel module."""
    found: dict[str, list[int]] = {}
    inside = kernel()

    def add(rel: str, what: str, line: int) -> None:
        found.setdefault(f"{rel}: {what}", []).append(line)

    for rel in sorted(inside):
        if not (ROOT / rel).is_file():
            continue
        s = scan(rel)
        for line, module, name in s.imports:
            lib = _io_library(module, name)
            target = _file_of(module)
            if lib:
                add(rel, f"imports {lib}", line)
            elif module in HOSTS:
                add(rel, f"imports {module}", line)
            elif target and target not in inside and target != rel:
                add(rel, f"imports {module} (outside the kernel)", line)
        for line, what in s.env:
            add(rel, f"reads {what}", line)
        for line, what in s.clock:
            add(rel, f"reads the clock ({what})", line)
    return found


# ── R2: client and relay never import each other ─────────────────────────────────────────────────────────────────
def side_violations() -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for rel in module_files():
        mine = side_of(rel)
        if mine == "shared":
            continue
        for line, module, _name in scan(rel).imports:
            target = _file_of(module)
            if target and side_of(target) not in (mine, "shared"):
                found.setdefault(f"{rel}: {mine} imports {module} ({side_of(target)})", []).append(line)
    return found


# ── the ratchets (report only) ───────────────────────────────────────────────────────────────────────────────────
def hub_reach() -> dict[str, int]:
    """Each module that imports `relay_server` (the hub itself aside) -> its `rs.` uses."""
    out = {}
    for rel in module_files():
        if dotted(rel) == HUB:
            continue
        s = scan(rel)
        if any(m == HUB for _l, m, _n in s.imports):
            out[rel] = s.hub_uses
    return out


def private_imports() -> dict[str, int]:
    """Each module -> how many private (`_x`) names it imports from a module of another context."""
    ctx = context_of()
    out: dict[str, int] = {}
    for rel in module_files():
        for _line, module, name in scan(rel).imports:
            target = _file_of(module)
            if (name and name.startswith("_") and not name.startswith("__") and target
                    and ctx.get(target) != ctx.get(rel)):
                out[rel] = out.get(rel, 0) + 1
    return out


def foreign_sql() -> dict[str, int]:
    """Each module -> how many SQL statements it has on tables another context owns."""
    owners = context_map()["tables"]
    ctx = context_of()
    out: dict[str, int] = {}
    for rel in module_files():
        n = sum(1 for _line, table in scan(rel).sql if table in owners and owners[table] != ctx.get(rel))
        if n:
            out[rel] = n
    return out


RATCHETS = {"hub_reach": hub_reach, "private_imports": private_imports, "foreign_sql": foreign_sql}
BLOCKING = {"kernel_purity": kernel_violations, "client_relay": side_violations}


@functools.lru_cache(maxsize=1)
def measure() -> dict:
    out: dict = {k: f() for k, f in BLOCKING.items()}
    out.update({k: f() for k, f in RATCHETS.items()})
    return out


def counts(m: dict | None = None) -> dict[str, int]:
    m = measure() if m is None else m
    return {
        "kernel_purity": sum(len(v) for v in m["kernel_purity"].values()),
        "client_relay": sum(len(v) for v in m["client_relay"].values()),
        "hub_importers": len(m["hub_reach"]),
        "hub_rs_uses": sum(m["hub_reach"].values()),
        "private_imports": sum(m["private_imports"].values()),
        "foreign_sql": sum(m["foreign_sql"].values()),
    }


def _baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


class BoundaryGuide(UserWarning):
    """A boundary ratchet went up: shown in the suite's summary, never a failure."""


# ── the tests ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_every_module_is_in_the_map_once_and_every_mapped_file_exists():
    files = set(module_files())
    listed: dict[str, list[str]] = {}
    for ctx, entry in context_map()["contexts"].items():
        for rel in entry["files"]:
            listed.setdefault(rel, []).append(ctx)
    unassigned = sorted(files - set(listed))
    twice = {rel: ctxs for rel, ctxs in listed.items() if len(ctxs) > 1}
    gone = sorted(set(listed) - files)
    assert not unassigned, f"modules in no context: add each to tests/fixtures/contexts.json: {unassigned}"
    assert not twice, f"modules in more than one context: {twice}"
    assert not gone, f"listed in tests/fixtures/contexts.json but not a module now (drop them): {gone}"


def test_the_kernel_and_sides_name_mapped_files_and_tables_have_known_owners():
    files = set(module_files())
    m = context_map()
    assert not sorted(kernel() - files), f"kernel files that are not modules: {sorted(kernel() - files)}"
    for side in ("relay", "client"):
        dead = [e for e in m["sides"][side] if e not in files and not any(f.startswith(e) for f in files)]
        assert not dead, f"{side} side entries that match no module: {dead}"
    both = [f for f in files if any(f == e or (e.endswith("/") and f.startswith(e)) for e in m["sides"]["relay"])
            and any(f == e or (e.endswith("/") and f.startswith(e)) for e in m["sides"]["client"])]
    assert not both, f"modules on both sides: {both}"
    unknown = {t: c for t, c in m["tables"].items() if c not in m["contexts"]}
    assert not unknown, f"tables owned by a context the map does not have: {unknown}"


def _new_blocking(name: str) -> list[str]:
    base = _baseline()[name]
    bad = []
    for key, lines in measure()[name].items():
        if len(lines) > len(base.get(key, [])):
            where = ", ".join(str(n) for n in lines)
            bad.append(f"{key} (line {where}; recorded {len(base.get(key, []))} time(s))")
    return bad


def test_r1_no_new_kernel_impurity():
    """The verifier kernel is what an outsider runs to check a relay: it must not reach a DB, the network, the
    environment, the clock or the relay's and client's own code. Today's exceptions are the baseline; none is added."""
    if RECORD:
        _write(measure())
    bad = _new_blocking("kernel_purity")
    assert not bad, ("new I/O in a verifier-kernel module (tests/fixtures/contexts.json `kernel`); pass the value in "
                     "from the caller instead:\n" + "\n".join(bad))


def test_r2_client_and_relay_never_import_each_other_beyond_the_baseline():
    bad = _new_blocking("client_relay")
    assert not bad, ("client code imports relay code, or the reverse (sides in tests/fixtures/contexts.json); move "
                     "the shared rule to a shared module both import:\n" + "\n".join(bad))


def test_fixed_blocking_entries_are_reported_for_recording():
    cur = measure()
    stale = []
    for name in BLOCKING:
        for key, lines in _baseline()[name].items():
            if len(cur[name].get(key, [])) < len(lines):
                stale.append(f"{name}: {key}: recorded {len(lines)}, now {len(cur[name].get(key, []))}")
    if stale:
        warnings.warn(BoundaryGuide("fixed since recorded (python tests/test_boundaries.py --update):\n"
                                    + "\n".join(stale)), stacklevel=2)


def test_ratchets_report_growth_and_print_the_counts():
    base = _baseline()
    cur = measure()
    grew = []
    for name in RATCHETS:
        for rel, n in cur[name].items():
            if n > base[name].get(rel, 0):
                grew.append(f"{name}: {rel}: {base[name].get(rel, 0)} -> {n}")
    now, then = counts(cur), counts(base)
    print("boundaries:", ", ".join(f"{k} {now[k]} (recorded {then[k]})" for k in now))
    if grew:
        warnings.warn(BoundaryGuide("boundary ratchets went up (a guideline; record with python "
                                    "tests/test_boundaries.py --update):\n" + "\n".join(grew)), stacklevel=2)


def test_the_scan_sees_what_it_should(tmp_path, monkeypatch):
    """The scanner on a known input: an I/O import, an env read, a clock read, a hub alias and a foreign table."""
    rel = "src/emporia/_probe_boundaries.py"
    src = ("import os\nfrom time import monotonic\nfrom emporia import relay_server as rs\n\n\ndef f():\n"
           "    import httpx\n    rs.get_db().execute('SELECT 1 FROM posts')\n    return os.environ.get('X'), "
           "monotonic(), httpx\n")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    (tmp_path / "src/emporia").mkdir(parents=True)
    (tmp_path / rel).write_text(src)
    scan.cache_clear()
    modules.cache_clear()
    try:
        s = scan(rel)
        assert ("emporia.relay_server", None) in [(m, n) for _l, m, n in s.imports]
        assert s.env == [(9, "os.environ")] and s.clock == [(9, "time.monotonic")]
        assert s.hub_uses == 1 and s.sql == [(8, "posts")]
        assert _io_library("httpx", None) == "httpx" and _io_library("urllib", "request") == "urllib.request"
    finally:
        scan.cache_clear()
        modules.cache_clear()


# ── recording ────────────────────────────────────────────────────────────────────────────────────────────────────
def _shrink(old: dict[str, list[int]], new: dict[str, list[int]]) -> dict[str, list[int]]:
    """Blocking entries only shrink: a key not recorded is not added, one seen more often keeps its recorded lines."""
    out = {}
    for key, lines in old.items():
        if key in new:
            out[key] = new[key] if len(new[key]) <= len(lines) else lines
    return out


def _write(m: dict, init: bool = False) -> None:
    old = None if init or not BASELINE.exists() else _baseline()
    blocking = {k: (m[k] if old is None else _shrink(old[k], m[k])) for k in BLOCKING}
    out = {
        "_note": "Recorded by tests/test_boundaries.py. kernel_purity and client_relay block: keys are `file: what`, "
                 "values the lines seen; they only shrink (--update never adds one). The rest are report-only "
                 "ratchets, recorded as they are. Record with: python tests/test_boundaries.py --update.",
        "counts": counts({**m, **blocking}),
        **{k: dict(sorted(v.items())) for k, v in blocking.items()},
        **{k: dict(sorted(m[k].items())) for k in RATCHETS},
    }
    BASELINE.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--init" in sys.argv or "--update" in sys.argv:
        _write(measure(), init="--init" in sys.argv)
    print(json.dumps(counts(), indent=1))
