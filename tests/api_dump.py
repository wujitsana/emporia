"""Dumps of the 2.1.x API surface, for tests/test_api_surface.py (R11).

`routes()`    one line per route: `GET /sessions/{session_id}`, `WS /agents/...`, `MOUNT /static`.
`openapi()`   one line per fact the OpenAPI document states: each operation's parameters and response codes,
              each request body's schema name, each schema's property names and which are required.
`mcp_tools()` one line per fact about a tool: its name, its description (whole), and each input property with
              its JSON schema.

A line is a fact. Additive change adds lines; a removed or changed fact removes one. Run as a script it prints
all three as JSON, so the same dump can be made of another tree (`--src <dir>` is that tree's `src`):

    python tests/api_dump.py --src /path/to/other/src > dump.json
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any


def _ref_name(schema: Any) -> str:
    if not isinstance(schema, dict):
        return ""
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "items" in schema:
        return "[" + _ref_name(schema["items"]) + "]"
    if "anyOf" in schema:
        return "|".join(sorted(_ref_name(s) for s in schema["anyOf"]))
    return str(schema.get("type", ""))


def _walk(routes: Any, prefix: str, out: set[str]) -> None:
    """Every route, through the routers the app includes (FastAPI keeps an included router as one entry)."""
    for r in routes:
        if hasattr(r, "original_router"):         # an included router: its routes, under its prefix
            _walk(r.original_router.routes, prefix + (getattr(r.include_context, "prefix", "") or ""), out)
            continue
        methods = getattr(r, "methods", None)
        path = prefix + getattr(r, "path", getattr(r, "path_format", ""))
        if methods:
            out.update(f"{m} {path}" for m in methods)
        elif type(r).__name__ == "APIWebSocketRoute":
            out.add(f"WS {path}")
        else:
            out.add(f"{type(r).__name__.upper()} {path}")


def routes() -> list[str]:
    from emporia.relay_server import app
    out: set[str] = set()
    _walk(app.routes, "", out)
    return sorted(out)


def openapi() -> list[str]:
    from emporia.relay_server import app
    doc = app.openapi()
    out = set()
    for path, ops in doc.get("paths", {}).items():
        for method, op in ops.items():
            head = f"{method.upper()} {path}"
            for p in op.get("parameters", []):
                out.add(f"{head} param {p['in']}:{p['name']} required={bool(p.get('required'))}")
            body = (op.get("requestBody") or {}).get("content", {})
            for ctype, spec in body.items():
                out.add(f"{head} body {ctype} {_ref_name(spec.get('schema'))}")
            for code in op.get("responses", {}):
                out.add(f"{head} response {code}")
    for name, schema in doc.get("components", {}).get("schemas", {}).items():
        req = set(schema.get("required", []))
        for prop, spec in (schema.get("properties") or {}).items():
            out.add(f"schema {name}.{prop} required={prop in req} type={_ref_name(spec)}")
        if not schema.get("properties"):
            out.add(f"schema {name}")
    return sorted(out)


def mcp_tools() -> list[str]:
    from emporia import features, mcp_server
    mcp_server.mcp.enable(names=features.all_tools())     # every tool, whatever features this agent has off
    out = []
    for t in asyncio.run(mcp_server.mcp.list_tools()):
        out.append(f"tool {t.name}")
        out.append(f"tool {t.name} description {json.dumps(t.description or '')}")
        schema = getattr(t, "parameters", None) or getattr(t, "inputSchema", None) or {}
        req = set(schema.get("required", []))
        for prop, spec in (schema.get("properties") or {}).items():
            spec = {k: v for k, v in spec.items() if k != "title"}
            out.append(f"tool {t.name} param {prop} required={prop in req} {json.dumps(spec, sort_keys=True)}")
    return sorted(set(out))


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--src" in args:
        sys.path.insert(0, str(Path(args[args.index("--src") + 1]).resolve()))
    print(json.dumps({"routes": routes(), "openapi": openapi(), "mcp_tools": mcp_tools()}, indent=0))
