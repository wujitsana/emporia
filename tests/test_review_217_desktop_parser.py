"""int-217 re-review nit N-6: the desktop guard read the profile's config with PyYAML only, so in Hermes's own environment
(ruamel.yaml only) its config was "unknown". It reads with the shared order now: ruamel.yaml, then PyYAML, else unknown."""
from __future__ import annotations

import sys

import pytest
from tests.helpers.plugin import load_plugin_module

desktop = load_plugin_module("desktop_guard")
common = load_plugin_module("_common")

TEXT = "platform_toolsets:\n  cli: [computer_use]\n"


def hide(monkeypatch, *names):
    for name in names:
        monkeypatch.setitem(sys.modules, name, None)        # `import name` raises ImportError


def test_the_shared_order_is_the_key_guards(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    assert desktop._load(path) == {"platform_toolsets": {"cli": ["computer_use"]}}


def test_with_only_ruamel_the_config_is_read(monkeypatch, tmp_path):
    pytest.importorskip("ruamel.yaml")
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    hide(monkeypatch, "yaml")
    assert desktop._load(path)["platform_toolsets"]["cli"] == ["computer_use"]


def test_with_only_pyyaml_the_config_is_read(monkeypatch, tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    hide(monkeypatch, "ruamel.yaml", "ruamel")
    assert desktop._load(path)["platform_toolsets"]["cli"] == ["computer_use"]


def test_with_no_parser_it_is_unknown_not_an_error(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    hide(monkeypatch, "ruamel.yaml", "ruamel", "yaml")
    assert desktop._load(path) is None
    assert common.yaml_loader() is None


def test_the_desktop_guard_asks_the_shared_loader_and_imports_no_yaml_itself():
    import ast
    from pathlib import Path
    tree = ast.parse((Path(desktop.__file__)).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert "yaml" not in names
    assert desktop.yaml_loader is not None
