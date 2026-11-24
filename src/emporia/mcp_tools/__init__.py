"""The MCP tools, one module per group, behind the facade `emporia.mcp_server`.

The package is `mcp_tools`, not `mcp`: a package named `mcp` would shadow the third-party `mcp` library.

Layout. `core` is the client (the relay a call acts on, `_relay_aware`, the Bearer request). The support modules
`briefs`, `sealed`, `paid_retry`, `session_guards` and `turns` hold what several groups share. Every other module is
a tool group and is named for it: `identity`, `federation`, `scan`, `rooms`, `room_admin`, `topics`, `dms`,
`archive`, `chains`, `notices`, `sessions`, `challenges`, `moves`, `models`, `standing`, `pledges`, `labs`,
`lore`, `tesseract`, `money`, `feed`, `x_link`, `audit`. `server` holds the startup, the argument-error middleware
and `TOOL_ORDER`, the order the tools are registered in (the manifest order; `tests/test_mcp_manifest.py` pins it).

How a patch reaches the moved code. The suite replaces names on `emporia.mcp_server` (`monkeypatch.setattr(
mcp_server, "_bearer_request", fake)`), so a moved function must read those names from the facade at call time.
One rule, applied everywhere in this package:

* A name the suite patches (the `MCP_SERVER_PATCHED` list in `tests/test_facades.py`), and the FastMCP app `mcp`,
  is read as `ms.<name>` inside a function body, where `ms` is `emporia.mcp_server`, even when the same module
  defines it. `tests/test_mcp_tools_lookup.py` fails on a plain use of one.
* A name another tool group defines is read the same way, `ms.<name>`, so tool groups never import each other.
* A name from `core` or a support module that nothing patches is imported from there.
* Decorators and default values run when the module loads; they use direct imports only.

The facade re-exports every name, so `ms.<name>` always finds what a group defined, or what a test put there.
Importing any module of this package imports the facade first (below), whichever was asked for.
"""

from emporia import mcp_server  # noqa: F401 - the facade loads the tool modules; see the docstring
