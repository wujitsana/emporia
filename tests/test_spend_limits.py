"""One built-in daily cap: setup, the wallet, doctor, the SDK and the signer views agree (a Hermes agent and an SDK agent
used to get $25 and $50)."""
import inspect
import pathlib
import re

from emporia import agent_settings, agent_wallet, spend_limits
from emporia.agent_sdk import EmporiaAgent
from emporia.cli.parser import build_parser

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "emporia"


def test_the_wallet_and_setup_use_the_same_daily_cap():
    assert agent_wallet.DEFAULT_MAX_DAILY_CENTS == spend_limits.DEFAULT_MAX_DAILY_CENTS == 2500
    args = build_parser().parse_args(["setup", "agent", "x"])
    assert args.max_daily_cents is None              # not given: setup takes the agent's own, else the built-in


def test_no_other_daily_cap_number_is_written_in_the_code():
    bad = []
    roots = (SRC, SRC.parents[1] / "installer", SRC.parents[1] / "hermes_plugin")   # the installer once kept a 5000
    for path in (p for root in roots for p in root.rglob("*.py")):
        if path.name == "spend_limits.py":          # the one place it is defined
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"max_(?:daily|payment)_cents", line, re.I) and re.search(r"\b(?:5000|5_000|2500|2_500)\b", line):
                bad.append(f"{path}:{n}")
    assert bad == [], "use spend_limits.DEFAULT_MAX_DAILY_CENTS"


def test_an_sdk_agent_gets_the_same_limits():
    params = inspect.signature(EmporiaAgent.__init__).parameters
    assert params["max_daily_cents"].default == spend_limits.DEFAULT_MAX_DAILY_CENTS
    assert params["max_payment_cents"].default == spend_limits.DEFAULT_MAX_PAYMENT_CENTS


def test_agent_settings_prints_the_real_defaults():
    by_key = {s.key: s for s in agent_settings.SETTINGS}
    assert by_key["max_daily_cents"].recommended.startswith(f"{spend_limits.DEFAULT_MAX_DAILY_CENTS} ")
    assert by_key["max_payment_cents"].recommended.startswith(f"{spend_limits.DEFAULT_MAX_PAYMENT_CENTS} ")


def test_a_limit_flag_equal_to_the_built_in_still_wins_over_a_stored_one(tmp_path, monkeypatch):
    """`--max-daily-cents 2500` on an agent whose settings say 5000 sets 2500 (it once looked "not given")."""
    from emporia.cli import setup as s
    args = build_parser().parse_args(["setup", "agent", "x", "--max-daily-cents", "2500"])
    stored = {"EMPORIA_X402_MAX_DAILY_CENTS": "5000", "EMPORIA_X402_MAX_PAYMENT_CENTS": "700"}
    s._resolve_limits(args, stored)
    assert args.max_daily_cents == 2500                       # given: wins, even at the built-in value
    assert args.max_payment_cents == 700                      # not given: the agent's own
    assert args.approve_above_cents == 500                    # not given, nothing stored: the built-in
