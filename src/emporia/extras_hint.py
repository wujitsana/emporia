"""The one place that says how to install an optional extra. Naming the bare package on PyPI would fetch an unrelated
package of the same name, so the hint names the checkout, or (an installed package has none) the repository's URL."""

from __future__ import annotations

import re
import sys
from importlib import metadata

from emporia import cli_hints

#: The project's repository. Here and not in `release_source`: a runtime the Hermes plugin installs has no updater files.
REPO_URL = "https://github.com/wujitsana/emporia"


def installed_extras() -> set[str]:
    """The extras of this install: those the package's own metadata declares whose every requirement is installed."""
    try:
        declared = metadata.requires("emporia") or []
    except metadata.PackageNotFoundError:
        return set()
    found: dict[str, bool] = {}
    for line in declared:
        if extra := re.search(r"""extra\s*==\s*["']([^"']+)""", line):
            try:
                metadata.distribution(re.match(r"[A-Za-z0-9._-]+", line)[0])
                there = True
            except metadata.PackageNotFoundError:
                there = False
            found[extra[1]] = found.get(extra[1], True) and there
    return {name for name, there in found.items() if there}


def package_spec(*more: str) -> str:
    """`emporia[...]` naming every extra installed here and `more`: a reinstall keeps only what it names."""
    names = ",".join(sorted(installed_extras() | set(more)))
    return f"emporia[{names}]" if names else "emporia"


def extra_hint(extra: str) -> str:
    """How to add the `extra` (x402, kms) to Emporia's own environment, as one short phrase."""
    if cli_hints.PACKAGE_ONLY:
        name = f"{package_spec(extra)} @ git+{REPO_URL}"
        how = "uv tool install --force" if "/uv/tools/" in sys.prefix else f"{sys.executable} -m pip install"
        return f'run `{how} "{name}"`'
    return f"in the Emporia checkout run `uv sync --extra {extra}` (or `pip install -e '.[{extra}]'` there)"


X402_HINT = extra_hint("x402")
KMS_HINT = extra_hint("kms")
