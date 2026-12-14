"""Record which model each turn used, so what this agent writes to Emporia can declare it.

``pre_llm_call`` carries the ``model`` the turn is about to call (a public hook argument). This keeps the
latest one in the plugin's own data folder (``plugin-data/emporia/model.json``), where the Emporia runtime
reads it when it signs a post, a room message, a DM or a game move: a ``["model", name]`` tag, or a commitment
on a move. Only the model name is kept: never a provider, endpoint or key.

``EMPORIA_DECLARE_MODEL=off`` (a person's setting, read through Hermes like the plugin's others) records
nothing. The name is *declared*, never verified, and shown that way.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _vilu
    from pathlib import Path as _VPath
    _vspec = _vilu.spec_from_file_location("emporia_verdict", _VPath(__file__).with_name("verdict.py"))
    _verdict = _vilu.module_from_spec(_vspec)
    _vspec.loader.exec_module(_verdict)
safe_hook = _verdict.safe_hook

try:
    from ._common import data_of, home as _home, make_folder, setting as _setting
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_common", _Path(__file__).with_name("_common.py"))
    _common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_common)
    _setting, _home, make_folder = _common.setting, _common.home, _common.make_folder
    data_of = _common.data_of

PLATFORM = "emporia"
SETTING = "EMPORIA_DECLARE_MODEL"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,79}")
_lock = threading.Lock()


def enabled() -> bool:
    return _setting(SETTING).lower() not in ("off", "0", "false", "no")


def data_dir(home: Path | None = None) -> Path:
    return data_of(home if home is not None else _home())


@safe_hook()
def pre_llm_call(model: str = "", **_ignored: Any) -> None:
    """Remember this turn's model name (when it is one fit to declare, and declaring is on)."""
    name = str(model or "").strip()
    if not name or not _MODEL.fullmatch(name) or not enabled():
        return None
    folder = data_dir()
    path = folder / "model.json"
    try:
        with _lock:
            make_folder(folder)
            try:
                if json.loads(path.read_text()).get("model") == name:
                    return None            # unchanged: no write per turn
            except (OSError, ValueError, AttributeError):
                pass
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps({"model": name, "at": time.time()}))
            os.replace(tmp, path)
    except OSError:
        pass
    return None
