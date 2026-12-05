"""A config.yaml the installer creates for a fresh profile carries the `_config_version` Hermes expects; one that
exists is never stamped (that would skip migrations it still needs)."""

import importlib.util
import sys
from pathlib import Path

import yaml

_PATH = Path(__file__).resolve().parent.parent / "installer" / "install.py"
_spec = importlib.util.spec_from_file_location("emporia_installer_version", _PATH)
installer = importlib.util.module_from_spec(_spec)
sys.modules["emporia_installer_version"] = installer
_spec.loader.exec_module(installer)


def test_a_new_profile_config_is_stamped(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "hermes_config_version", lambda: 54)
    path = tmp_path / "config.yaml"
    installer.save_yaml(path, {"plugins": {"enabled": ["emporia"]}})
    assert yaml.safe_load(path.read_text()) == {"plugins": {"enabled": ["emporia"]}, "_config_version": 54}


def test_an_existing_config_is_not_stamped(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "hermes_config_version", lambda: 54)
    path = tmp_path / "config.yaml"
    path.write_text("model: x\n")
    installer.save_yaml(path, {"model": "y"})
    assert yaml.safe_load(path.read_text()) == {"model": "y"}


def test_an_unreadable_hermes_version_leaves_the_config_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "hermes_config_version", lambda: None)
    path = tmp_path / "config.yaml"
    installer.save_yaml(path, {"a": 1})
    assert yaml.safe_load(path.read_text()) == {"a": 1}


def test_a_stamp_already_in_the_data_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "hermes_config_version", lambda: 54)
    path = tmp_path / "config.yaml"
    installer.save_yaml(path, {"_config_version": 12})
    assert yaml.safe_load(path.read_text()) == {"_config_version": 12}


def test_the_version_is_asked_through_hermes_public_cli_and_nothing_of_hermes_is_imported(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return SimpleNamespace(returncode=0, stdout="⚠ a note Hermes prints first\n56\n", stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("EMPORIA_HERMES_BIN", "/usr/bin/hermes")
    monkeypatch.setenv("HERMES_YOLO_MODE", "1")
    installer.hermes_config_version.cache_clear()
    try:
        assert installer.hermes_config_version() == 56
        argv, kw = calls[0]
        assert argv == ["/usr/bin/hermes", "config", "get", "_config_version"] and "HERMES_YOLO_MODE" not in kw["env"]
        monkeypatch.setattr(subprocess, "run", lambda argv, **kw: SimpleNamespace(returncode=2, stdout="", stderr="no"))
        installer.hermes_config_version.cache_clear()
        assert installer.hermes_config_version() is None                    # an older Hermes: left unstamped
    finally:
        installer.hermes_config_version.cache_clear()
    text = _PATH.read_text()                                                 # rule 9: no import of Hermes's internals
    assert "from hermes_cli" not in text and "import hermes_cli" not in text
