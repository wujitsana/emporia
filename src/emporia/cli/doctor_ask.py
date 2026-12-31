"""What `emporia doctor` asks other programs, each question once and a few side by side.

Starting Hermes costs seconds of CPU, and most of doctor's time went to starting it: one launch after another, several
for each agent. `ask_first` puts the questions every check needs before the checks run, as many side by side as the
machine has cores (four at most); the checks then find the answers kept (`rounds.asked_once`, `hermes_settings.read`).
A question that fails here is not kept: the check that needs it asks again and says what went wrong, as before.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

#: Settings through which a GitHub credential reaches an agent (the names `gh` and git tooling read).
GITHUB_TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_PAT")


def _asked() -> dict[str, int]:
    """Every name doctor asks about in every profile, with the least length that counts."""
    from emporia.cli.common import installer
    return {**dict.fromkeys(GITHUB_TOKEN_NAMES, 1), **dict.fromkeys(installer()._PROVIDER_KEYS.values(), 1),
            "A2A_TRUSTED_PEERS": 1, "API_SERVER_KEY": 16}


def held(profile: Path, names: dict[str, int]) -> dict[str, bool]:
    """Whether the profile holds each name, with at least that many characters: booleans only, no value is read.
    Within doctor all of `_asked` is one question to Hermes; anywhere else only `names` are asked about."""
    from emporia import profile_env, rounds
    asked = _asked()
    if rounds.asking_once() and names.items() <= asked.items():
        every = rounds.once(("held", str(profile)), lambda: profile_env.present(profile / ".env", asked))
        return {n: every[n] for n in names}
    return profile_env.present(profile / ".env", names)


def ask_first(agents: list[Path], alone: bool = False) -> None:
    from emporia import hermes_layout, profile_env, rounds
    from emporia.cli.wake import this_profile_name
    others = [] if alone else [p for a in agents for p in hermes_layout.profiles(hermes_layout.root_of(a))]
    everyone = dict.fromkeys([*agents, *others])
    questions = [lambda p=p: rounds.jobs_or_none(this_profile_name(p)) for p in agents]
    questions += [lambda p=p: held(p, {"API_SERVER_KEY": 16}) for p in agents]
    questions += [lambda p=p: profile_env.read(p / ".env") for p in everyone]       # `profile_clash` compares them all

    def quietly(ask) -> None:
        try:
            ask()
        except Exception:  # noqa: BLE001 — the check that needs it asks again and reports it
            pass
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        list(pool.map(quietly, questions))
