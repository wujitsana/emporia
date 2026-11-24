"""Finding 7: the admin token goes only where the person said, never to a URL an agent wrote into its profile .env."""

import argparse

from emporia import config, signer_host
from emporia.cli import signer as cli_signer


def _args(url: str = "") -> argparse.Namespace:
    return argparse.Namespace(url=url, socket="")


def test_a_url_filled_from_a_profile_dotenv_is_not_used(monkeypatch, tmp_path):
    monkeypatch.setenv("EMPORIA_SIGNER_URL", "http://127.0.0.1:9/agents-own-listener")
    monkeypatch.setitem(config.FILLED_FROM_DOTENV, "EMPORIA_SIGNER_URL", str(tmp_path / ".env"))
    monkeypatch.setenv("EMPORIA_SIGNER_SOCKET", str(tmp_path / "signer.sock"))
    url = cli_signer._signer_url(_args())
    assert "agents-own-listener" not in url and url.startswith("unix://")


def test_the_persons_own_variable_and_flag_still_work(monkeypatch):
    monkeypatch.setenv("EMPORIA_SIGNER_URL", "http://127.0.0.1:8790")
    monkeypatch.delitem(config.FILLED_FROM_DOTENV, "EMPORIA_SIGNER_URL", raising=False)
    assert cli_signer._signer_url(_args()) == "http://127.0.0.1:8790"
    assert cli_signer._signer_url(_args("http://127.0.0.1:1")) == "http://127.0.0.1:1"


def test_the_sudo_commands_the_signer_prints_read_no_profile_dotenv():
    assert "EMPORIA_NO_DOTENV=1" in signer_host.service_env().split()
