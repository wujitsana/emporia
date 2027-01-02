"""`emporia doctor`'s lines about who this agent's person is and how it blesses.

Two things a person should be able to read at a glance: which turns count as theirs (a local surface, or the sender ids
they named: every other messaging sender is a guest, and nothing is paid in a guest's turn), and whether the blessing
settings say what they meant (a value that is not one of the words reads as off, and an amount out of range as 0.03).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


def _turn_kinds():
    """The plugin's own `turn_kinds` (it imports nothing from Emporia), from the checkout this runtime is."""
    path = Path(__file__).resolve().parents[3] / "hermes_plugin" / "emporia" / "turn_kinds.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("emporia_turn_kinds_doctor", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def doctor_blessings(rep: Any, dotenv: dict[str, str], name: str, profile: Path | None = None) -> None:
    """Lines on `rep` (`ok`/`warn`): which platforms count as the person, and the two blessing settings."""
    from emporia import blessing, profile_env
    kinds = _turn_kinds()
    if kinds is not None:
        rep.ok("the person's turns: " + kinds.describe(lambda n: dotenv.get(n, "")))
        read = {*kinds.USER_LISTS, "GATEWAY_ALLOWED_USERS"}
        held = {n for n, value in dotenv.items() if value}
        if profile is not None:                  # `dotenv` holds the listed names only: the profile says which others it has
            held |= set(profile_env.held_names(profile / ".env", r"[A-Z0-9_]+_ALLOWED_USERS"))
        other = sorted(n for n in held if n.endswith("_ALLOWED_USERS") and not n.endswith("_GROUP_ALLOWED_USERS")
                       and not n.startswith("EMPORIA_") and n not in read)
        if other and not dotenv.get(kinds.PERSON_SENDERS):
            rep.warn(f"{', '.join(other)}: a list Emporia does not read, so nobody is the person on that platform (you are a "
                     "guest there: nothing is paid in turns you start)",
                     f"if that platform's senders can be trusted to be you, set {kinds.PERSON_SENDERS}=platform:id in "
                     f"{name}'s .env")
    if why := blessing.mode_problem(dotenv):
        rep.warn(why, f"set EMPORIA_BLESSINGS=own, ask or off in {name}'s .env (or `emporia setup agent {name} --blessings own`)")
    if why := blessing.amount_env_problem(dotenv):
        rep.warn(why, f"set EMPORIA_BLESSING_AMOUNT=0.03 (0.01 to 0.10) in {name}'s .env")
