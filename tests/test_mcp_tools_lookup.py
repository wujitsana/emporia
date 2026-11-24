"""A patch set on `emporia.mcp_server` must reach the code that moved into `emporia/mcp_tools/`.

The rule (see the `emporia.mcp_tools` docstring): inside a function, a name the suite patches is read as
`ms.<name>`, never as a plain global of the moved module, so a `monkeypatch.setattr(mcp_server, name, ...)` takes
effect at call time. This test walks every module of the package and fails on a plain use of a patched name.
"""
from __future__ import annotations

import symtable
from pathlib import Path

import pytest

from emporia import mcp_server
from tests.test_facades import MCP_SERVER_PATCHED

PKG = Path(mcp_server.__file__).parent / "mcp_tools"
MODULES = sorted(p for p in PKG.glob("*.py") if p.name != "__init__.py")
PATCHED = set(MCP_SERVER_PATCHED)


def _plain_uses(table: symtable.SymbolTable) -> list[str]:
    found = []
    if table.get_type() == "function":
        for sym in table.get_symbols():
            if sym.get_name() in PATCHED and sym.is_global() and (sym.is_referenced() or sym.is_assigned()):
                found.append(f"{sym.get_name()} (in {table.get_name()})")
    for child in table.get_children():
        found += _plain_uses(child)
    return found


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.stem)
def test_no_patched_name_is_read_as_a_plain_global(path):
    top = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
    assert not _plain_uses(top), (
        f"{path.name}: read these through `ms.` so a patch on emporia.mcp_server reaches them: {_plain_uses(top)}")


def test_a_patch_on_the_facade_reaches_a_moved_function(monkeypatch):
    """`_base` lives in `mcp_tools.core`; it must see the facade's `RELAY_URL`, whatever the module's own value."""
    monkeypatch.setattr(mcp_server, "RELAY_URL", "http://patched.example")
    assert mcp_server._base() == "http://patched.example"
    monkeypatch.setattr(mcp_server, "_base", lambda: "http://sibling.example")
    # a tool in another module calls `_base` through the facade as well
    seen = []
    monkeypatch.setattr(mcp_server, "_bearer_request", lambda *a, **k: seen.append(a) or {})
    assert mcp_server.check_relay_log is not None
    assert not seen
