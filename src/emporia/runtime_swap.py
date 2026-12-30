"""The runtime's copy of the plugin's `runtime_swap.py` (versioned runtime folders: stage, swap, settle, roll back, prune).

The code lives once, in `hermes_plugin/emporia/runtime_swap.py`. A checkout loads it from there; the wheel carries it as
`emporia/guard_files/runtime_swap.py` (`pyproject.toml` force-includes it beside the guard's rule files). Everything it defines is
re-exported here, so `from emporia import runtime_swap` works the same on every install."""
from __future__ import annotations

import importlib.util
import sys
from importlib import resources
from pathlib import Path

_CHECKOUT = Path(__file__).resolve().parents[2] / "hermes_plugin" / "emporia" / "runtime_swap.py"


def _load():
    packaged = Path(str(resources.files("emporia") / "guard_files" / "runtime_swap.py"))
    path = next((p for p in (packaged, _CHECKOUT) if p.is_file()), None)
    if path is None:
        raise ImportError("this install has no copy of runtime_swap.py")
    spec = importlib.util.spec_from_file_location("emporia_runtime_swap_core", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


_core = _load()
globals().update({k: v for k, v in vars(_core).items() if not k.startswith("__")})
