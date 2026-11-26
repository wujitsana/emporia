"""The one place that says how to install an optional extra. `pip install 'emporia[x402]'` would fetch an unrelated
package of the same name from PyPI, so the hint names the checkout."""

from __future__ import annotations


def extra_hint(extra: str) -> str:
    """How to add the `extra` (x402, kms) to Emporia's own environment, as one short phrase."""
    return f"in the Emporia checkout run `uv sync --extra {extra}` (or `pip install -e '.[{extra}]'` there)"


X402_HINT = extra_hint("x402")
KMS_HINT = extra_hint("kms")
