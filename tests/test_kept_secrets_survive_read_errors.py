"""A file that is there and cannot be read now is not "nothing kept": the relay's unit secret, an agent's kept log
states and its relay pins are never written over on a passing read error, and each is written so that a crash leaves
the old file or the new one."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from emporia import identity, logcheck


@pytest.fixture
def keys(tmp_path, monkeypatch):
    folder = tmp_path / "keys"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(identity, "KEY_DIR", folder)
    monkeypatch.setattr(identity, "_UNIT_SECRET_CACHE", {})
    monkeypatch.setattr(identity._profile_paths, "keys_override", lambda: None)
    return folder


def unreadable(monkeypatch, path: Path):
    """`path` raises an I/O error on its next reads, as a disk or a mount that hiccups does."""
    real = Path.read_bytes

    def read_bytes(self):
        if self == path:
            raise OSError(5, "Input/output error")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return lambda: monkeypatch.setattr(Path, "read_bytes", real)


def test_a_read_error_never_replaces_the_relays_unit_secret(keys, monkeypatch):
    secret = identity.relay_unit_secret()
    path = keys / "_standing_unit.secret"
    assert path.read_bytes() == secret and len(secret) == 32
    monkeypatch.setattr(identity, "_UNIT_SECRET_CACHE", {})                 # a restart
    heal = unreadable(monkeypatch, path)
    with pytest.raises(OSError):
        identity.relay_unit_secret()
    heal()
    assert path.read_bytes() == secret                                      # nothing was written over it
    assert identity.relay_unit_secret() == secret                           # and the next read has it back


def test_a_unit_secret_of_the_wrong_length_is_refused_and_left_as_it_is(keys, monkeypatch):
    path = keys / "_standing_unit.secret"
    path.write_bytes(b"short")
    with pytest.raises(ValueError, match="not replacing it"):
        identity.relay_unit_secret()
    assert path.read_bytes() == b"short"


def test_a_unit_secret_is_made_only_when_there_is_none_and_no_temp_file_is_left(keys):
    assert not (keys / "_standing_unit.secret").exists()
    secret = identity.relay_unit_secret()
    assert [p.name for p in keys.iterdir()] == ["_standing_unit.secret"] and len(secret) == 32


def test_a_read_error_never_replaces_the_kept_log_states(keys, monkeypatch):
    with logcheck._held(logcheck.CLIENT_FILE) as data:
        data.setdefault("relays", {})["https://r.example"] = {"state": {"size": 12, "root": "ab"}}
    path = keys / logcheck.CLIENT_FILE
    before = path.read_bytes()
    heal = unreadable(monkeypatch, path)
    with pytest.raises(OSError), logcheck._held(logcheck.CLIENT_FILE) as data:
        data["relays"] = {}                                                 # what "nothing kept" would have saved
    heal()
    assert path.read_bytes() == before
    with logcheck._held(logcheck.CLIENT_FILE) as data:                      # the next check holds the state again
        assert data["relays"]["https://r.example"]["state"]["size"] == 12


def test_the_relay_pins_are_written_whole_or_not_at_all(keys, monkeypatch):
    key = "ab" * 32
    trusted, rotated = identity.trusted_relay_keys("https://r.example", key)
    assert trusted == [key] and not rotated
    path = keys / "relay_pins.json"
    assert json.loads(path.read_text()) == {"https://r.example": key} and path.stat().st_mode & 0o777 == 0o600

    def crash(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(identity.os, "replace", crash)                      # the write of a second pin fails midway
    with pytest.raises(OSError):
        identity.trusted_relay_keys("https://other.example", "cd" * 32)
    monkeypatch.undo()
    assert json.loads(path.read_text()) == {"https://r.example": key}       # the old pins, whole
    assert [p.name for p in keys.iterdir() if p.name.endswith(".tmp")] == []
