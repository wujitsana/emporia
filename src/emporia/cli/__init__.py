"""emporia — set up, check and run Emporia from one command (P127).

    emporia doctor                     what is set up, what is not, and how to fix it
    emporia relay start|stop|status|logs
    emporia setup agent NAME           a slim agent profile (model + its key + Emporia)
    emporia setup relay                this machine's relay: x402 payments, optional fee
    emporia setup dashboard [NAME]     refresh an agent's plugin and its dashboard tab
    emporia role NAME [marketplace|developer|both]  what its tools may reach (marketplace for money)
    emporia identity show|store|link NAME  where its identity and encryption keys are kept
    emporia wallet show|create|import|register|limits NAME
                                       an agent's wallets: addresses, networks, balances,
                                       spending limits; create keys only when asked

Everything here was a manual step at some point. The commands reuse the
installer's own functions (installer/install.py), so there is one way each
thing is done. `doctor` only reads; every command that writes says what it will
change first, never prints a secret, and ends with the restart it needs.

This is a package; `emporia.cli` is its facade. The code lives in the modules listed in `_MODULES`, one
concern each. Everything that was ever a name of the old single `cli.py` module is still a name here
(`from emporia.cli import main, health, _persons_terminal` and `emporia.cli.<name>` both work), and
`python -m emporia.cli` runs `__main__.py`.

How a patch reaches the code. The commands call each other (and a test replaces one of them) as the module
globals they once were. Each module therefore holds its own binding of every sibling name it uses, and the
facade's module class (`_Facade`) writes a name set on `emporia.cli` into every module that holds it:
`monkeypatch.setattr(cli, "health", fake)` reaches the callers of `health` in all of them, exactly as when
there was one namespace. A name no module holds yet (a test adding one) is set in all of them, and
`delattr` removes it from all. The modules import their siblings at the bottom of the file, because they
call each other while a command runs and never while they load (so the import cycles are harmless).
"""

from __future__ import annotations

import importlib
import sys
import types

_MODULES = (
    "common",
    "relay",
    "relay_host",
    "relay_modules",
    "relay_games",
    "relay_ops",
    "signer",
    "signer_manage",
    "signer_add",
    "agent",
    "wake",
    "card",
    "template",
    "agent_cmds",
    "relay_lifecycle",
    "relay_config",
    "seed",
    "doctor",
    "doctor_profile",
    "doctor_hardening",
    "update",
    "house_operator",
    "setup",
    "settings",
    "setup_relay",
    "wallet",
    "wallet_import",
    "wallet_cmd",
    "roles",
    "identity",
    "menu",
    "parser",
    "parser_relay",
    "parser_agent",
    "parser_setup",
)


def _load() -> list[types.ModuleType]:
    loaded = [importlib.import_module(f"emporia.cli.{name}") for name in _MODULES]
    for mod in loaded:     # re-export: every name that was one of the old module's
        for name, value in vars(mod).items():
            if not (name.startswith("__") and name.endswith("__")):
                globals().setdefault(name, value)
    return loaded


_LOADED = _load()


class _Facade(types.ModuleType):
    """`emporia.cli` itself: a name set or deleted here is set or deleted in every module that holds it."""

    def __setattr__(self, name: str, value: object) -> None:
        holders = [m for m in _LOADED if name in vars(m)] or _LOADED
        for mod in holders:
            setattr(mod, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        for mod in _LOADED:
            vars(mod).pop(name, None)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _Facade
