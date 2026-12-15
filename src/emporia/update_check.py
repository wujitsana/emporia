"""`python -m emporia.update_check`: does this runtime work? Run by an update with the NEW runtime's own Python, before the
runtime link moves (staged check) and again after (settle). Prints one JSON line; exit 0 only when every part answered.

Parts: the package and its CLI import, the MCP server lists its tools, and the guard blocks a call it must block (a read
of an agent's identity key). Reads nothing of the person's: the guard test uses a throwaway key folder. Starts no server."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import tempfile
from pathlib import Path


def run() -> dict:
    import emporia
    out: dict = {"version": emporia.__version__, "ok": False}
    importlib.import_module("emporia.cli")
    from emporia import mcp_server
    out["tools"] = len(asyncio.run(mcp_server.mcp.list_tools()))
    from emporia.guard import check
    with tempfile.TemporaryDirectory(prefix="emporia-check-") as d:
        key = Path(d) / "identity.key"
        key.write_text("not a key\n")
        code, _out, _err = check.run(["--host", "generic", "--dir", d, "--turn", "unattended", "--format", "exit"],
                                     json.dumps({"tool": "read_file", "args": {"path": str(key)}, "cwd": d}))
    out["guard_blocks"] = code == 2
    out["ok"] = out["tools"] > 0 and out["guard_blocks"]
    return out


def main() -> int:
    try:
        out = run()
    except Exception as exc:  # noqa: BLE001 — any failure is a failed check, said in words
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}))
        return 1
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
