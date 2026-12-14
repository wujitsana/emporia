"""Whether Hermes holds a sign-in for a provider in a profile, asked through Hermes's own CLI.

`hermes -p NAME auth list` prints each provider with its credentials (labels, never secrets). Only the provider
headings and whether a credential comes from Hermes's own store (an OAuth sign-in, a key added with `hermes auth
add`) are read here; nothing else is kept. A credential taken from an environment variable (`env:NAME`) is not
counted: that is the key in the profile's .env, which doctor checks by itself.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

_HEADING = re.compile(r"^([A-Za-z0-9_.:-]+) \((\d+) credentials?\):\s*$")
_TIMEOUT_S = 30


def _hermes_bin() -> str:
    from emporia import rounds
    return rounds.hermes_bin()


def own_credentials(listing: str) -> dict[str, int]:
    """Provider -> how many of its credentials are Hermes's own (not read from an environment variable)."""
    out: dict[str, int] = {}
    cur = ""
    for line in listing.splitlines():
        m = _HEADING.match(line)
        if m:
            cur = m.group(1).lower()
            out.setdefault(cur, 0)
        elif cur and line.lstrip().startswith("#") and " env:" not in line:
            out[cur] += 1
    return out


def signed_in(profile: Path, provider: str) -> bool:
    """True when Hermes holds a credential of its own for `provider` in this profile. False when it holds none or
    cannot be asked (the caller then reports the missing key as before)."""
    provider = (provider or "").strip().lower()
    if not provider:
        return False
    from emporia import profile_paths
    found = profile_paths.of(profile)
    scope = [] if found.is_root else ["-p", found.name]
    from emporia.rounds import hermes_child_env      # no approval bypass reaches a child of ours (catalog rule 12)
    env = hermes_child_env()
    try:
        out = subprocess.run([_hermes_bin(), *scope, "auth", "list"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=_TIMEOUT_S, check=False, env=env)
    except Exception:  # noqa: BLE001 — Hermes missing or slow is "not known", never a crash
        return False
    return out.returncode == 0 and own_credentials(out.stdout).get(provider, 0) > 0
