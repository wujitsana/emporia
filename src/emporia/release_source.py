"""Which release is the latest, for a host that is not Hermes: `releases.json` on the project's main branch.

Read ONLY when a person runs `emporia update` (or `--check`); nothing schedules it. The file names, for each release, its
version, its full commit, that commit's tree and the oldest version this release still talks to. A commit named by hand
(`--to <full sha>`) always wins over the file, and must be on the project's main branch (GitHub's compare answers) unless
`--any-branch` says otherwise. After the fetch the commit and tree are verified again (`runtime_swap.verify_checkout`), so the
file and GitHub are not the trust root: the commit is.
"""
from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable

REPO_URL = "https://github.com/wujitsana/emporia"
RELEASES_URL = "https://raw.githubusercontent.com/wujitsana/emporia/main/releases.json"
COMPARE_URL = "https://api.github.com/repos/wujitsana/emporia/compare/main...{sha}"
_SHA = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"\d+\.\d+\.\d+")


class NoRelease(Exception):
    """The release list could not be read, or a commit is not one the project released."""


def fetch_text(url: str, timeout: float = 20.0) -> str:
    if not url.startswith("https://"):
        raise NoRelease(f"{url} is not an https address")
    req = urllib.request.Request(url, headers={"User-Agent": "emporia-update", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310 — https only, checked above
            return resp.read(1_000_000).decode("utf-8")
    except (OSError, ValueError) as exc:
        raise NoRelease(f"could not read {url}: {exc}") from exc


def check_entry(entry: object) -> dict:
    """One release entry, whole or refused: version, a full sha and tree, the oldest version supported."""
    if not isinstance(entry, dict):
        raise NoRelease("a release entry is not an object")
    version, sha, tree, oldest = (entry.get(k) for k in ("version", "sha", "tree", "oldest_supported"))
    if not (isinstance(version, str) and _VERSION.fullmatch(version) and isinstance(sha, str) and _SHA.fullmatch(sha)
            and isinstance(tree, str) and _SHA.fullmatch(tree) and isinstance(oldest, str) and _VERSION.fullmatch(oldest)):
        raise NoRelease("a release entry needs version, a full sha, a full tree and oldest_supported")
    return {"version": version, "sha": sha, "tree": tree, "oldest_supported": oldest}


def parse(text: str) -> tuple[dict, list[dict]]:
    """(latest, every release) from the text of `releases.json`."""
    try:
        data = json.loads(text)
        latest = check_entry(data["latest"])
        every = [check_entry(e) for e in data.get("releases", [])]
    except (ValueError, KeyError, TypeError) as exc:
        raise NoRelease(f"releases.json is not readable ({exc})") from exc
    return latest, every


def latest(fetch: Callable[[str], str] = fetch_text, url: str = RELEASES_URL) -> dict:
    return parse(fetch(url))[0]


def on_main(sha: str, fetch: Callable[[str], str] = fetch_text) -> bool:
    """Whether GitHub says main contains `sha` (the same question `installer/relay-update.sh` asks)."""
    try:
        status = json.loads(fetch(COMPARE_URL.format(sha=sha))).get("status", "")
    except (NoRelease, ValueError, AttributeError):
        return False
    return status in ("identical", "behind")
