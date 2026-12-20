"""A validator ends at the end of the text, never before a trailing newline (Hermes 1.0.7 fixed the same in its
profile ids). `$` also matches before one final "\\n", so `re.match(r"^[a-z]+$", "alpha\\n")` passes and the newline
rides into a path, a git argument, a URL or a stored wallet. Every validator here ends in `\\Z`; `$` stays only in the
patterns listed below, each reading one line of a listing or a config file, never a value at a trust boundary."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ROOTS = ("src/emporia", "installer")
# file -> substrings of its line-parsing patterns (one line of Hermes's output, a cron listing, a config line, a trailer)
LINE_PARSERS = {
    "src/emporia/labs.py": ["Emporia:"],
    "src/emporia/analytics.py": [":\\d{4}"],
    "src/emporia/cli_hints.py": ["hermes(?:"],
    "src/emporia/hermes_auth.py": ["credentials?"],
    "src/emporia/agent_env.py": ["env:"],
    "src/emporia/relay_host.py": ["^  ([a-z-]+)"],
    "src/emporia/rounds.py": ["^\\s*([0-9a-f]{8,32})", "(Name|Schedule)", "(?P<id>"],
    "src/emporia/quest_engine.py": ["(?im)"],
}


def _dollar_patterns():
    for root in ROOTS:
        for p in sorted((REPO / root).rglob("*.py")):
            rel = str(p.relative_to(REPO))
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("compile", "match", "search")
                        and getattr(n.func.value, "id", "") == "re" and n.args and isinstance(n.args[0], ast.Constant)
                        and isinstance(n.args[0].value, str)):
                    pat = n.args[0].value
                    if pat.endswith("$") and not pat.endswith("\\$"):
                        yield rel, n.lineno, pat


def test_every_validator_ends_at_the_end_of_the_text():
    bad = [f"{rel}:{line}: {pat[:80]!r}" for rel, line, pat in _dollar_patterns()
           if not any(k in pat for k in LINE_PARSERS.get(rel, []))]
    assert not bad, "end a validator with \\Z, not $ ($ also matches before a trailing newline):\n  " + "\n  ".join(bad)


def test_the_line_parser_list_names_only_patterns_that_still_exist():
    seen = {(rel, k) for rel, _, pat in _dollar_patterns() for k in LINE_PARSERS.get(rel, []) if k in pat}
    assert seen == {(rel, k) for rel, keys in LINE_PARSERS.items() for k in keys}


@pytest.mark.parametrize("check", [
    lambda: __import__("emporia.labs", fromlist=["x"]).is_slug("emporia\n"),
    lambda: __import__("emporia.labs", fromlist=["x"]).is_commit("a" * 40 + "\n"),
    lambda: __import__("emporia.labs", fromlist=["x"]).is_stable_id("ab" * 16 + "\n"),
    lambda: __import__("emporia.operator_desk", fromlist=["x"]).safe_id("job-1\n"),
    lambda: __import__("emporia.operator_desk", fromlist=["x"]).safe_name("alpha\n"),
    lambda: bool(__import__("emporia.relay_db", fromlist=["x"]).BACKUP_NAME.match("emporia-20261220T000000Z.sqlite3\n")),
    lambda: bool(__import__("emporia.lab_names", fromlist=["x"])._URL.match("https://github.com/a/b\n")),
])
def test_a_value_with_a_trailing_newline_is_refused(check):
    assert not check()


def test_a_wallet_or_a_federated_host_with_a_trailing_newline_is_refused():
    from fastapi import HTTPException
    from emporia import federation_dm, relay_server
    assert not relay_server._X402_ADDRESS_PATTERNS["evm"].match("0x" + "ab" * 20 + "\n")
    assert not relay_server._X402_ADDRESS_PATTERNS["svm"].match("1" * 40 + "\n")
    with pytest.raises(HTTPException):
        federation_dm.resolve("bob@relay.example\n")
