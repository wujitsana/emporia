"""Where this Emporia is installed, and the managed layout for hosts that are not Hermes.

A managed install keeps its runtime under one root (`~/.local/share/emporia/`, or `$XDG_DATA_HOME/emporia/`):

    runtime-<sha12>/    code and its own .venv, one folder per version (`emporia.runtime_swap` moves between them)
    runtime             a link to the one in use
    update-state.json   what is current, what is kept, what the last update did

A host's hook line or MCP entry names `<root>/runtime/.venv/bin/python` (or `emporia-mcp` beside it), so an update never
changes a path in the host's own config: the link moves, the entry stays. Windows links are out of scope (decision D12): an
install there is not managed and `emporia update` prints the command for the way it was installed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

from emporia import runtime_swap


def default_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    return (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "emporia"


def managed_root(prefix: str | Path | None = None) -> Path | None:
    """The root of the managed layout this interpreter runs from, else None. A hand-made `runtime` link beside a
    folder called `runtime-<sha>` is what marks it; the Hermes plugin's layout (plugin-data/emporia) is the same shape and is
    reported separately by `kind()`."""
    venv = Path(prefix if prefix is not None else sys.prefix).resolve()
    folder = venv.parent
    if venv.name == ".venv" and folder.name.startswith(runtime_swap.PREFIX) and (folder.parent / runtime_swap.LINK).is_symlink():
        return folder.parent
    return None


def stable_python() -> str:
    """The Python a host's config should name: the `runtime` link's, when this is a versioned runtime, else this one's."""
    root = managed_root()
    return str(root / runtime_swap.LINK / ".venv" / "bin" / "python") if root else sys.executable


def stable_bin(name: str) -> str | None:
    """`emporia`, `emporia-mcp`… through the link, when it exists there; None when this is not a versioned runtime."""
    root = managed_root()
    path = root / runtime_swap.LINK / ".venv" / "bin" / name if root else None
    return str(path) if path is not None and path.exists() else None


def kind() -> str:
    """How this install was made: `hermes` (the catalog plugin's runtime), `managed`, `checkout` (a git working copy),
    `uv-tool`, `pip` or `unmanaged`. Read from where the code sits and the install record; nothing is run or fetched."""
    from emporia import cli_hints
    here = Path(__file__).resolve().parents[2]
    if cli_hints.via_plugin(here):
        return "hermes"
    if managed_root() is not None:
        return "managed"
    if (here / ".git").exists() and (here / "pyproject.toml").is_file():
        return "checkout"
    prefix = str(Path(sys.prefix).resolve())
    if "/uv/tools/" in prefix:
        return "uv-tool"
    try:
        from importlib import metadata
        dist = metadata.distribution("emporia")
        return "pip" if (dist.read_text("INSTALLER") or "").strip() in ("pip", "uv") else "unmanaged"
    except Exception:  # noqa: BLE001 — no install record: say so
        return "unmanaged"


def install_command(kind_: str, sha: str, repo: str) -> str:
    """The one exact command for a manager that is not ours, naming the release's full commit (never a branch)."""
    url = f"git+{repo}@{sha}"
    # the same extra again when it is installed: a reinstall without it takes paying away (agents.txt installs it)
    name = "emporia[x402]" if importlib.util.find_spec("eth_account") else "emporia"
    if kind_ == "uv-tool":
        return f'uv tool install --force "{name} @ {url}"'
    return f'{sys.executable} -m pip install --upgrade "{name} @ {url}"'


def read_wiring_records(key_dirs: list[Path]) -> list[dict]:
    """The `host-wiring.json` of each key folder (what `emporia agent connect --apply` wrote and where): [] for none."""
    out = []
    for d in key_dirs:
        try:
            data = json.loads((Path(d) / "host-wiring.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append({**data, "key_dir": str(d)})
    return out
