"""Where Hermes keeps its profiles (P295): now `profile_paths`; these names stay for importers of 2.1.2 and older."""

from __future__ import annotations

from pathlib import Path

from emporia import profile_paths

DEFAULT = profile_paths.DEFAULT


def root_of(profile: Path) -> Path:
    """The Hermes root a profile belongs to (the profile itself for the root)."""
    return profile_paths.of(profile).root


def name_of(profile: Path) -> str:
    return profile_paths.of(profile).name


def scope_of(profile: Path) -> str:
    """What follows `hermes` in a command for this profile: `-p NAME `, or nothing for the default one."""
    name = name_of(profile)
    return "" if name == profile_paths.DEFAULT else f"-p {name} "


def profiles(root: Path) -> list[Path]:
    """Every profile under a root, the root itself first when it is one."""
    return [h.path for h in profile_paths.profiles(root)]


containing_profile = profile_paths.containing_profile
key_dirs = profile_paths.key_dirs
