"""A profile `hermes emporia setup` made: marked, so a setup stopped part way finishes it as a new agent later;
and taking back the plugin setup put into an existing profile the person then chose not to use. Self-contained."""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

MARK = ("plugin-data", "emporia", "made-by-setup")


def _path(root: Path, name: str) -> Path:
    return (root / "profiles" / name).joinpath(*MARK)


def mark(root: Path, name: str, make_folder: Callable[[Path], object]) -> None:
    """Note in a profile setup just made that it is Emporia's (never raises)."""
    try:
        p = _path(root, name)
        make_folder(p.parent)
        p.write_text("made by hermes emporia setup; the agent was not finished when this was written\n")
    except OSError:
        pass


def made(root: Path, name: str) -> bool:
    return _path(root, name).is_file()


def remove_plugin(name: str, timeout: float, env: dict[str, str]) -> None:
    """Take back the plugin installed into an existing profile a moment ago, through Hermes's own remove."""
    hermes = shutil.which("hermes")
    if hermes:
        try:
            subprocess.run([hermes, "-p", name, "plugins", "remove", "emporia"], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout, env=env)
        except (subprocess.TimeoutExpired, OSError):
            print(f"  The Emporia plugin is still installed in {name}: `hermes -p {name} plugins remove emporia` removes it.")
