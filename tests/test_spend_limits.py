"""One built-in daily cap: setup, the wallet, doctor and the signer views agree (a Hermes agent and an SDK agent used to
get $25 and $50)."""
import pathlib
import re

from emporia import agent_wallet, spend_limits
from emporia.cli.parser import build_parser

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "emporia"


def test_the_wallet_and_setup_use_the_same_daily_cap():
    assert agent_wallet.DEFAULT_MAX_DAILY_CENTS == spend_limits.DEFAULT_MAX_DAILY_CENTS == 2500
    args = build_parser().parse_args(["setup", "agent", "x"])
    assert args.max_daily_cents == spend_limits.DEFAULT_MAX_DAILY_CENTS


def test_no_other_daily_cap_number_is_written_in_the_code():
    bad = []
    for path in SRC.rglob("*.py"):
        if path.name == "spend_limits.py":          # the one place it is defined
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if "MAX_DAILY_CENTS" in line and re.search(r"\b(?:5000|5_000|2500|2_500)\b", line):
                bad.append(f"{path.relative_to(SRC)}:{n}")
    assert bad == [], "use spend_limits.DEFAULT_MAX_DAILY_CENTS"
