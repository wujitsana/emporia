"""The plugin folder as the `hermes_sdk` release would ship it, built from today's: the legacy files removed, `__init__.py`
exporting `plugin`, and the manifest's rows for that entry."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import yaml

PLUGIN = Path(__file__).resolve().parents[2] / "hermes_plugin" / "emporia"
#: What only the `register(ctx)` entry runs from: removing these and changing `__init__.py` removes it.
LEGACY = ("adapter.py", "host.py", "platform_entry.py")
HOOKS = ("on_session_finalize", "post_compaction", "post_llm_call", "post_tool_call", "pre_llm_call", "pre_tool_call",
         "subagent_start", "subagent_stop", "transform_tool_result")


def build(dest: Path) -> Path:
    shutil.copytree(PLUGIN, dest, ignore=shutil.ignore_patterns("__pycache__", *LEGACY))
    (dest / "__init__.py").write_text('from .sdk_entry import plugin\n\n__all__ = ["plugin"]\n')
    spec = importlib.util.spec_from_file_location("emporia_sdk_package_names", dest / "env_names.py")
    names = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(names)
    manifest = yaml.safe_load((dest / "plugin.yaml").read_text(encoding="utf-8"))
    manifest["optional_env"] += names.later_rows()
    manifest["provides_hooks"] = list(HOOKS)
    manifest["requires_hermes"] = ">=1.1.2"
    (dest / "plugin.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return dest
