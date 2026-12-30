"""The one place that says how to install an optional extra. Naming the bare package on PyPI would fetch an unrelated
package of the same name, so the hint names the checkout, or (an installed package has none) the repository's URL."""

from __future__ import annotations

import sys

from emporia import cli_hints
from emporia.release_source import REPO_URL


def extra_hint(extra: str) -> str:
    """How to add the `extra` (x402, kms) to Emporia's own environment, as one short phrase."""
    if cli_hints.PACKAGE_ONLY:
        # x402 again beside another extra: a reinstall keeps only what it names (agents.txt installs x402)
        name = f"emporia[{','.join(sorted({extra, 'x402'}))}] @ git+{REPO_URL}"
        how = "uv tool install --force" if "/uv/tools/" in sys.prefix else f"{sys.executable} -m pip install"
        return f'run `{how} "{name}"`'
    return f"in the Emporia checkout run `uv sync --extra {extra}` (or `pip install -e '.[{extra}]'` there)"


X402_HINT = extra_hint("x402")
KMS_HINT = extra_hint("kms")
