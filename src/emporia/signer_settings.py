"""The signer's network settings (signer.env), shared by every agent it holds: what adding one would set,
and whether the signer already has agents."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from emporia.signer import NETWORK_SETTINGS


def pending(values: dict, path: Path) -> dict[str, str]:
    """The network settings in `values` that the file at `path` does not hold yet."""
    have = {ln.partition("=")[0] for ln in (path.read_text().splitlines() if path.exists() else [])}
    return {k: v for k, v in values.items() if k in NETWORK_SETTINGS and v and k not in have}


def has_agents(signer_dir: Path) -> bool:
    root = signer_dir / "agents"
    return root.is_dir() and any(p.is_dir() for p in root.iterdir())


def shown(value: str) -> str:
    """A setting as printed: an RPC URL by its scheme and host only (a key often sits in its path, query or user part)."""
    if "://" not in value:
        return value
    parts = urlsplit(value)
    hidden = bool(parts.path.strip("/") or parts.query or parts.fragment or "@" in parts.netloc)
    return f"{parts.scheme}://{parts.hostname or ''}{f':{parts.port}' if parts.port else ''}{'/…' if hidden else ''}"
