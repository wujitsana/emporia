"""An install hint never names `emporia[...]` on PyPI (an unrelated package); one module words it."""

from importlib import metadata
from pathlib import Path

import pytest

from emporia import extras_hint

SRC = Path(__file__).resolve().parent.parent / "src"


def test_no_pypi_emporia_extra_hint():
    bad = []
    for f in SRC.rglob("*.py"):
        if f.name == "agents_txt.py":   # its git+ form installs from the repo, not from PyPI
            continue
        text = f.read_text(encoding="utf-8")
        if "pip install 'emporia[" in text or 'pip install "emporia[' in text:
            bad.append(str(f))
    assert not bad, bad


def test_hint_names_the_checkout():
    from emporia.extras_hint import KMS_HINT, X402_HINT
    assert "uv sync --extra x402" in X402_HINT and "checkout" in X402_HINT
    assert "uv sync --extra kms" in KMS_HINT


@pytest.mark.parametrize("have,named", [
    ({"eth-account", "solders"}, "emporia[solana,x402]"),
    ({"boto3", "eth-account"}, "emporia[kms,x402]"),
    (set(), "emporia"),
])
def test_an_update_names_every_extra_found_installed(monkeypatch, have, named):
    """Review 12-30: `uv tool install --force` rebuilds from what is named, so an update that named x402 alone dropped
    solana and kms."""
    from emporia import managed
    declared = ["httpx<1", 'eth-account<0.15; extra == "x402"', 'solders<0.28; extra == "solana"',
                'boto3<2; extra == "kms"']
    monkeypatch.setattr(metadata, "requires", lambda name: declared)

    def distribution(name):
        if name not in have:
            raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, "distribution", distribution)
    for kind in ("uv-tool", "pip"):
        assert f'"{named} @ git+https://x@' + "a" * 40 in managed.install_command(kind, "a" * 40, "https://x")
    assert extras_hint.package_spec("kms") == (named.replace("[", "[kms,").replace("kms,kms", "kms") if "[" in named
                                               else "emporia[kms]")
