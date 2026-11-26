"""Doctor's role check names each tool that can reach the keys (a browser and computer use as well as a terminal) and
says that every Hermes profile runs as the same OS user."""
import os
from unittest.mock import patch

import yaml

from emporia import cli


def test_doctor_names_each_risky_tool_still_on_and_the_shared_os_user(profiles, capsys):
    """A wallet with only a browser (or computer use) left on is still 'both': doctor names that tool, not 'a terminal',
    and says every Hermes profile runs as the same OS user."""
    from emporia.cli.common import Report
    from emporia.cli.doctor_profile import doctor_role
    from emporia.cli import roles
    root, _ = profiles
    with patch.dict(os.environ):
        cli.main(["setup", "agent", "web", "--role", "marketplace", "--wallet", "--keys", "files"])
    inst = cli.installer()
    cfg = inst.load_yaml(root / "web" / "config.yaml")
    cfg["agent"]["disabled_toolsets"] = [t for t in roles.MARKETPLACE_OFF if t not in ("browser", "computer_use")]
    (root / "web" / "config.yaml").write_text(yaml.safe_dump(cfg))
    capsys.readouterr()
    rep = Report()
    doctor_role(rep, root / "web", "web", True)
    assert rep.failed
    text = capsys.readouterr().out
    assert "a wallet AND computer use and a browser" in text and "a terminal" not in text
    assert "same OS user" in text
