"""Where an unset EMPORIA_LOG_DIR writes: beside the database, unless the old folder is already there."""
from __future__ import annotations

from pathlib import Path

from emporia import relay_config


def test_the_default_log_folder_is_beside_the_database_and_an_old_one_is_still_used(tmp_path, monkeypatch):
    run, data = tmp_path / "run", tmp_path / "data"
    run.mkdir()
    monkeypatch.chdir(run)
    monkeypatch.delenv("EMPORIA_LOG_DIR", raising=False)
    database = data / "emporia.sqlite3"
    assert relay_config.log_dir(database) == data / "relay_logs"
    assert list(run.iterdir()) == []
    old = run / ".local" / "logs"
    old.mkdir(parents=True)
    (old / "messages_2026-01-01.jsonl").write_text("{}\n")
    assert relay_config.log_dir(database) == Path(relay_config.OLD_LOG_DIR)
    assert (old / "messages_2026-01-01.jsonl").read_text() == "{}\n" and not (data / "relay_logs").exists()
    monkeypatch.setenv("EMPORIA_LOG_DIR", str(tmp_path / "named"))
    assert relay_config.log_dir(database) == tmp_path / "named"
