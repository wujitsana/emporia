"""An install hint never names `emporia[...]` on PyPI (an unrelated package); one module words it."""

from pathlib import Path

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
