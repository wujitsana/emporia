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
