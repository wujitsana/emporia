"""2.1.2 item 12: names the Hermes plugin and the runtime both carry (the plugin imports nothing of Emporia) fail here
when the two copies drift. The desktop-control block is pinned verbatim in test_desktop_guard.py; the word lists in
test_name_words.py. Item 11: the relay has no test-client branch."""
import ast
from pathlib import Path

from emporia import agent_env, desktop_control

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"


def _plugin_literal(filename: str, name: str):
    """The value of a top-level `NAME = <literal>` (or `frozenset(<literal>)`) in a plugin file, without importing it."""
    body = ast.parse((PLUGIN / filename).read_text()).body
    shared = ast.parse((PLUGIN / "_common.py").read_text()).body      # a constant may live in the plugin's shared file
    consts = {n.targets[0].id: n.value for n in [*shared, *body] if isinstance(n, ast.Assign)
              and isinstance(n.targets[0], ast.Name)
              and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
    for node in body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            value = node.value
            if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "frozenset":
                value = value.args[0]
            value = ast.parse(ast.unparse(value), mode="eval").body   # a name of a string constant counts as its text
            for sub in ast.walk(value):
                for _field, child in ast.iter_fields(sub):
                    if isinstance(child, list):
                        child[:] = [consts.get(getattr(c, "id", None), c) for c in child]
            return ast.literal_eval(value)
    raise AssertionError(f"{filename} has no {name}")


def test_the_plugins_relay_only_names_are_the_runtimes():
    plugin = set(_plugin_literal("setup_cli.py", "_NOT_THE_RUNTIMES"))
    plugin_own = {"EMPORIA_PYTHON", "EMPORIA_NO_DOTENV", "EMPORIA_AGENT_TOOL"}   # the plugin's own child settings and mark
    assert plugin - plugin_own <= set(agent_env.RELAY_ONLY_NAMES) | set(agent_env.OPERATOR_KEY_NAMES)
    assert {"EMPORIA_RELAY_ENV_FILE", "EMPORIA_RELAY_HOST", "EMPORIA_RELAY_PORT"} <= plugin


def test_a_leftover_operator_key_reaches_neither_the_bridge_nor_setups_children():
    """The removed operator key may still sit in a profile's .env (a real key): the plugin hands it to no process."""
    assert set(agent_env.OPERATOR_KEY_NAMES) <= set(_plugin_literal("setup_cli.py", "_NOT_THE_RUNTIMES"))
    assert set(agent_env.OPERATOR_KEY_NAMES) <= set(_plugin_literal("bridge_env.py", "_NOT_THE_BRIDGES"))


def test_the_plugins_vault_families_are_the_runtimes():
    assert _plugin_literal("setup_cli.py", "_VAULT_FAMILIES") == agent_env.VAULT_FAMILIES
    assert _plugin_literal("bridge_env.py", "_VAULT_FAMILIES") == agent_env.VAULT_FAMILIES


def test_the_plugins_always_blocked_desktop_tools_are_the_runtimes():
    always = set(_plugin_literal("desktop_guard.py", "ALWAYS"))
    assert always == set(desktop_control.COMPUTER_TOOLS) | set(desktop_control.CDP_TOOLS) | {"browser_vault"}
    assert always <= set(desktop_control.COMPUTER_TOOLS) | set(desktop_control.BROWSER_TOOLS)
    assert _plugin_literal("desktop_guard.py", "EXTRA_SETTING") == "EMPORIA_DESKTOP_TOOLS"
    assert "EMPORIA_DESKTOP_TOOLS" in (REPO / "src" / "emporia" / "desktop_control.py").read_text()


def test_the_relay_has_no_test_client_branch():
    """The suite lists Starlette's "testclient" host as rate-limit exempt in tests/conftest.py, as an operator lists a
    proxy IP; the relay's own code never names it."""
    assert "testclient" not in (REPO / "src" / "emporia" / "relay_server.py").read_text()
    from emporia import relay_server
    assert "testclient" in relay_server._RATE_LIMIT_EXEMPT_HOSTS                     # by the conftest fixture
