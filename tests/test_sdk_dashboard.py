"""The dashboard's backend in the `hermes_sdk` package, which has no `host.py`: it asks Hermes itself for the profile."""

from __future__ import annotations

import importlib.util
import sys
from types import ModuleType

import pytest

from tests.helpers import sdk_package

pytest.importorskip("fastapi")


@pytest.mark.parametrize("build", ["sdk", "legacy"])
def test_the_request_s_profile_is_hermess_answer(build, tmp_path, monkeypatch):
    folder = sdk_package.build(tmp_path / "package") if build == "sdk" else sdk_package.PLUGIN
    for name in ("a", "b"):
        (tmp_path / "profiles" / name).mkdir(parents=True)
    asked = {"home": str(tmp_path / "profiles" / "a")}
    constants, scope = ModuleType("hermes_constants"), ModuleType("agent.secret_scope")
    constants.get_hermes_home = lambda: asked["home"]
    constants.mkdir_under_hermes_home = lambda path: path.mkdir(parents=True, exist_ok=True)
    scope.current_secret_scope_home = lambda: None
    scope.current_secret_scope = lambda: None
    scope.get_secret = lambda name, default="": default
    for name, mod in (("hermes_constants", constants), ("agent", ModuleType("agent")), ("agent.secret_scope", scope)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "emporia_host", raising=False)
    monkeypatch.setenv("HERMES_HOME", asked["home"])              # the profile the dashboard was started as
    spec = importlib.util.spec_from_file_location(f"emporia_dash_{build}", folder / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    try:
        assert api._home().name == "a"
        asked["home"] = str(tmp_path / "profiles" / "b")         # `?profile=b`: Hermes's override, not the environment
        assert api._home().name == "b"
    finally:
        sys.modules.pop("emporia_host", None)
