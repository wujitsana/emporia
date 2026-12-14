"""What differs from host to host, as data: a host's tool names and arguments (mapped to the guard's own), the host's config
files (which an agent must not rewrite, or the hook that guards it goes), the words of its permission modes and its output.

A new host is a row here and a golden test. A host whose hook protocol is not confirmed gets no row (`generic`'s JSON shape is
the documented fallback).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: A host tool: (the guard's name for it, {host argument name: guard argument name}). An argument not named passes unchanged.
Tool = tuple[str, dict[str, str]]

FORMATS = ("json", "exit", "claude-code")


@dataclass(frozen=True)
class Host:
    name: str
    default_format: str
    tools: dict[str, Tool] = field(default_factory=dict)
    #: where the payload keeps the tool's name, its input, the folder it runs in and the host's permission mode
    keys: tuple[str, str, str, str] = ("tool", "args", "cwd", "permission_mode")
    #: permission modes in which the host answers a question by itself: a person turn is then no person at the keyboard
    self_answering: frozenset[str] = frozenset()
    #: the host's user-level config, which only a person writes: tails of a path wherever it sits (`.claude.json`)
    config_tails: tuple[str, ...] = ()
    #: the same under the user's home (`~/...`), as absolute rows; the folder `~/.claude` itself is one (no move, delete or copy onto it; what lies below it is free)
    config_home: tuple[str, ...] = ()
    #: the project's own config (a coding agent works on it with the person's yes: asked, refused where nobody can answer)
    project_tails: tuple[str, ...] = ()
    mcp_prefix: str = "mcp__"


GENERIC = Host(name="generic", default_format="json")

CLAUDE_CODE = Host(
    name="claude-code", default_format="claude-code",
    tools={
        "Bash": ("terminal", {}),
        "Read": ("read_file", {"file_path": "path"}),
        "Write": ("write_file", {"file_path": "path"}),
        "Edit": ("edit", {"file_path": "path"}),
        "MultiEdit": ("edit", {"file_path": "path"}),
        "NotebookEdit": ("edit", {"notebook_path": "path", "new_source": "new_string"}),
        "Glob": ("search_files", {}),
        "Grep": ("search_files", {}),
        "WebFetch": ("web_extract", {}),
        "WebSearch": ("web_search", {}),
        "Task": ("delegate_task", {"prompt": "goal"}),
    },
    keys=("tool_name", "tool_input", "cwd", "permission_mode"),
    self_answering=frozenset({"bypassPermissions", "dontAsk"}),
    config_tails=(".claude.json",),
    config_home=("~/.claude.json", "~/.claude/settings.json", "~/.claude/settings.local.json", "~/.claude"),
    project_tails=(".mcp.json", ".claude/settings.json", ".claude/settings.local.json"),
)

HOSTS: dict[str, Host] = {h.name: h for h in (GENERIC, CLAUDE_CODE)}


def get(name: str) -> Host | None:
    return HOSTS.get(name)


def translate(host: Host, name: str, given: Any) -> tuple[str, dict[str, Any]]:
    """(the guard's tool name, its arguments) for a host's call. A name the map does not know passes as it is: the guard then
    judges it by every argument it carries (what the shape rule already does for an unknown tool)."""
    args = dict(given) if isinstance(given, dict) else {}
    ours, rename = host.tools.get(name, (name, {}))
    out = {rename.get(k, k): v for k, v in args.items()}
    if name == "MultiEdit" and isinstance(args.get("edits"), list):
        out["new_string"] = "\n".join(str(e.get("new_string", "")) for e in args["edits"] if isinstance(e, dict))
        out["old_string"] = "\n".join(str(e.get("old_string", "")) for e in args["edits"] if isinstance(e, dict))
    return ours, out


def _tails(key_dirs: tuple[str, ...]) -> tuple[str, ...]:
    """The last two names of each agent folder (`agent/keys`), as Hermes's keys row has `.hermes/keys`: the folder's name behind a
    variable nobody can fill (`$D/agent/keys/a.key`) is still the keys folder. The last name alone would be every folder called `keys`."""
    out = []
    for d in key_dirs:
        parts = [p for p in d.replace("\\", "/").split("/") if p]
        if len(parts) >= 2:
            out.append("/".join(parts[-2:]).lower())
    return tuple(dict.fromkeys(out))


def place_rows(host: Host, key_dirs: tuple[str, ...], home: str) -> list[dict]:
    """The places the guard judges a call by on this host: the agent directories (nothing reads them), and the host's own config
    files (anything may read them, nothing the agent runs writes them)."""
    rows: list[dict] = [{
        "place": "keys", "at": (), "abs": tuple(key_dirs), "folder": True, "read": False, "above": True, "tails": _tails(key_dirs),
        "hints": (), "code": (),
        "why": "the agent's keys folder: never read, printed or changed by its own tools"}]
    if host.config_tails or host.config_home:
        rows.append({
            "place": "config", "at": (), "abs": tuple(home + "/" + p[2:] for p in host.config_home) if home else (),
            "folder": False, "read": True, "above": False,
            "tails": host.config_tails, "hints": (".claude.json",), "code": ((".claude", "settings"),),
            "why": "the host's own settings: its server entry, its permissions and the hook that guards this agent"})
    if host.project_tails:
        rows.append({
            "place": "project", "at": (), "abs": (), "folder": False, "read": True, "above": False,
            "tails": host.project_tails, "hints": (".mcp.json",), "code": ((".mcp.json",),),
            "why": "the project's own host settings and MCP servers: changed with the person's yes"})
    return rows
