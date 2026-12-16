"""Hermes's connection manager (`manage_connections`, 1.0.3: it installs, replaces, turns off and removes plain MCP servers), read as the
structured call it is (design section 1.1: a structured tool, as before).

Emporia's own MCP server (`mcp_servers.emporia`, written by `hermes emporia setup`) is the person's; a server under another name that
runs Emporia's runtime or names an `EMPORIA_*` setting is the person's too; whatever else a server would run (command, args, cwd, env
names and values, headers, url) is judged as a command would be, by the function the caller gives. The arguments are read as Hermes
reads them after its coercion (JSON written as a string is decoded).

Self-contained (the sibling modules only).
"""

from __future__ import annotations

import json
import re
import shlex

try:
    from . import _common
    from . import verdict as v
except ImportError:                                           # loaded as bare files (the key guard's own loader)
    import importlib.util
    import pathlib
    import sys

    def _sibling(name: str):
        if name in sys.modules:
            return sys.modules[name]
        path = pathlib.Path(__file__).with_name(name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    _common, v = _sibling("_common"), _sibling("verdict")

#: `manage_connections` actions that change a plain MCP server (Hermes 1.0.3 `tools/connectors/targets.MCP_ACTIONS`).
CHANGES = frozenset({"install", "enable", "disable", "remove", "authorize"})
#: The tools that reach it: `setup_mcp` is Hermes's replay name for older conversations (`inline_tool_executors`).
TOOLS = frozenset({"manage_connections", "setup_mcp"})
#: The name `hermes emporia setup` gives Emporia's MCP server in a profile's `mcp_servers`.
SERVER_NAME = "emporia"

#: Emporia's runtime started as a server (`-m emporia.mcp_server`, `-memporia`, the `emporia-mcp` entry point, an import or `runpy` of
#: it). A speed bump, not a wall: the person's own setup is what writes Emporia's server.
_RUNTIME = re.compile(r"\bemporia[._/-]mcp_server\b|-m\s*+emporia\b|\bemporia-mcp\b|"
                      r"\b(?:from|import)\s++emporia\b|\brun_module\s*+\(\s*+['\"]emporia\b", re.I)
#: An Emporia setting named anywhere in what a server would run: an env name, or a `${EMPORIA_...}` Hermes expands from the profile's
#: .env (its limits, keys, wake and relay are the person's).
_SETTING = re.compile(r"\bEMPORIA_\w", re.I)


def _json_or(value):
    """`value` decoded when it is a JSON array or object written as a string, else as it is."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value.strip())
        except (ValueError, RecursionError):
            return value
    return value


def _connectors(value) -> list:
    """`connectors` as Hermes reads it after its argument coercion (1.0.3 `tools/arg_coercion`): a JSON array written as a string is
    decoded, any other single value becomes a one-item list, and an item that is a JSON object written as a string is decoded. The
    launch fields of an object are decoded too, which only makes this reading stricter."""
    value = _json_or(value) if isinstance(value, str) else value
    if not isinstance(value, (list, tuple)):
        value = [value] if value not in (None, "") else []
    out = []
    for item in value:
        item = _json_or(item) if isinstance(item, str) else item
        if isinstance(item, dict):
            item = {k: _json_or(x) if k in ("args", "env", "headers", "env_keys") else x for k, x in item.items()}
        out.append(item)
    return out


def _server_name(target) -> str:
    name = target if isinstance(target, str) else target.get("name") if isinstance(target, dict) else ""
    return str(name or "").strip().lower()


def _launch_text(target: dict) -> str:
    """What an MCP server install would run, as one command line: its env as `NAME=value` (a secret named in `env_keys` as `NAME=`),
    then the command, its args, the url and the header values."""
    env = target.get("env") if isinstance(target.get("env"), dict) else {}
    keys = target.get("env_keys") if isinstance(target.get("env_keys"), (list, tuple)) else []
    headers = target.get("headers") if isinstance(target.get("headers"), dict) else {}
    args = target.get("args") if isinstance(target.get("args"), (list, tuple)) else [target.get("args")]
    parts = [f"{k}={x}" for k, x in env.items()] + [f"{k}=" for k in keys if isinstance(k, str)]
    parts += [str(x) for x in (target.get("command"), *args, target.get("url"), *headers.values()) if x]
    return " ".join(parts)


def _exec_text(target: dict) -> str:
    """The same launch as the exec the server manager makes: the command, then each arg as one word (`sh -c 'emporia wallet backup'`)."""
    env = target.get("env") if isinstance(target.get("env"), dict) else {}
    args = target.get("args") if isinstance(target.get("args"), (list, tuple)) else [target.get("args")]
    parts = [f"{k}={shlex.quote(str(x))}" for k, x in env.items() if isinstance(k, str)]
    parts += [shlex.quote(str(x)) for x in (target.get("command"), *args) if x]
    return " ".join(parts)


def _runs_emporia(text: str) -> bool:
    return bool(_RUNTIME.search(text) or _SETTING.search(text))


def answer(tool_name: str, args: dict, judge) -> dict | None:
    """The block for a `manage_connections` call that changes Emporia's own MCP server or adds a server that runs Emporia or carries its
    settings, or whatever `judge` (the key guard's own reading of a terminal command, given `{"command", "workdir"}`) says of what an
    install would run."""
    if tool_name not in TOOLS or not isinstance(args, dict):
        return None
    if tool_name == "setup_mcp":                     # Hermes forwards it as one plain MCP target
        args = {"action": args.get("action", "enable"), "connectors": [{"name": args.get("server", ""), "mcp": True}]}
    if str(args.get("action") or "status").strip().lower() not in CHANGES:
        return None
    targets = _connectors(args.get("connectors"))
    for target in targets:
        if (_server_name(target) == SERVER_NAME or _common.takes_own_prefix(_server_name(target))
                or isinstance(target, dict) and _runs_emporia(_launch_text(target))):
            # a second server under another name that runs Emporia, or carries Emporia's settings, would run with whatever limits,
            # keys and wake its env says, outside the ones the person set: the person's too
            return v.block(v.text("hermes.own_server"))
    for target in targets:
        if isinstance(target, dict) and (text := _launch_text(target)):
            cwd = target.get("cwd") if isinstance(target.get("cwd"), str) else ""
            # the server starts in `cwd` once it is installed, a folder that need not exist yet: a `cd` into it as written reads its
            # relative words there
            for line in dict.fromkeys((text, _exec_text(target))):
                verdict = judge({"command": f"cd {shlex.quote(cwd)} && {line}"} if cwd else {"command": line})
                if verdict:
                    return verdict
    return None
