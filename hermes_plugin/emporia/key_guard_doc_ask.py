"""A document that spells a person-only command or setting: asked about, not refused.

A README, changelog or note may show `emporia wallet mainnet` or `EMPORIA_WAKE=open`; as text in a document it does
nothing. So when every file a write names is a documentation file and the guard would have refused only for those two
reasons (a person-only command, a person setting), the person is asked instead (Hermes's approval prompt; with nobody
to answer it fails closed). The rule key covers that exact text in that exact file only. A write to anything else, and
every command that writes (`printf ... > notes.md`), stays refused.

Imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

DOC_SUFFIXES = (".md", ".markdown", ".txt", ".rst", ".adoc")
#: A file that runs by itself or that a tool runs by name; a profile's scripts/cron folders; hooks and workflows.
_NOT_A_DOC = re.compile(
    r"\.(?:sh|bash|zsh|fish|command|service|timer|desktop|mk|ps1|pth)$"
    r"|(?:^|/)(?:makefile|gnumakefile|justfile|crontab|\.envrc|package\.json|conftest\.py|sitecustomize\.py"
    r"|usercustomize\.py|cmakelists\.txt|(?:docker|container)file(?:\.[\w.-]+)?|soul\.md"
    r"|(?:requirements|constraints)[\w.-]*\.txt"
    r"|\.(?:bashrc|zshrc|profile|bash_profile|zprofile|bash_aliases|zshenv|zlogin|zlogout|bash_logout|zsh_aliases))$"
    r"|(?:^|/)\.(?:git|husky|githooks|github/workflows|gitlab-ci\.yml|circleci)(?:/|$)"
    r"|(?:^|/)(?:hooks|workflows)/"
    r"|(?:^|/)cron(?:\.\w+)?/|/var/spool/cron/"
    r"|(?:^|/)scripts/"
    r"|\.env(?:\.[\w.-]+)?$|(?:^|/)config\.ya?ml(?:\.|$)|\.(?:ya?ml|toml|ini|json)(?:\.|$)", re.I)
_SHEBANG, _PATCH_SHEBANG = re.compile(r"\s*#!"), re.compile(r"(?m)^\+#!")
_PATCH_PATHS = re.compile(r"\*\*\*\s*(?:Update|Add|Move\s+to|Move\s+File)\s*:?\s*(?:File:)?\s*([^\n]+)", re.I)
_ARGS = ("content", "text", "new_string", "new_str", "file_text", "patch")


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in _strings(v)] if isinstance(value, (list, tuple)) else []


def _paths(args: dict) -> list[str]:
    paths = [t for key in ("path", "file_path") for t in _strings(args.get(key))]
    for patch in _strings(args.get("patch")):
        for m in _PATCH_PATHS.finditer(patch):
            paths += [p.strip() for p in re.split(r"\s*(?:->|=>)\s*", m.group(1)) if p.strip()]
    return paths


def _resolve(path: str, workdir: str) -> str:
    full = Path(os.path.expanduser(path))
    if not full.is_absolute():
        full = Path(os.path.expanduser(workdir) if workdir else os.getcwd()) / full
    return os.path.realpath(os.path.normpath(full))


def _in_home_scripts(real: str) -> bool:
    home = os.environ.get("HERMES_HOME")
    if not home:
        return False
    return any(Path(real).is_relative_to(Path(os.path.realpath(home)) / folder) for folder in ("scripts", "cron"))


def _on_disk_shebang(real: str) -> bool:
    try:
        with open(real, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def is_doc_write(args: dict, workdir: str) -> bool:
    """Whether every file this write names (a move's destination too) is a documentation file."""
    paths = _paths(args)
    if not paths:
        return False
    if any(_SHEBANG.match(t) for key in _ARGS if key != "patch" for t in _strings(args.get(key))):
        return False
    if any(_PATCH_SHEBANG.search(t) for t in _strings(args.get("patch"))):
        return False
    for path in paths:
        real = _resolve(path, workdir)
        for shown in (path.replace("\\", "/"), real.replace("\\", "/")):
            if not shown.lower().endswith(DOC_SUFFIXES) or _NOT_A_DOC.search(shown):
                return False
        if _in_home_scripts(real) or _on_disk_shebang(real):
            return False
    return True


def verdict(args: dict, workdir: str, text: str, hit, block_message: str) -> dict:
    """The answer for a write refused only for what its text spells: an approval request if every file is a doc,
    else the block. `hit` is the regex (or test function) that matched `text`, used to name the line."""
    block = {"action": "block", "message": block_message}
    if not is_doc_write(args, workdir):
        return block
    test = hit.search if hasattr(hit, "search") else hit
    found = hit.search(text) if hasattr(hit, "search") else None
    line = next((ln for ln in text.splitlines() if test(ln)), "")
    shown = " ".join((found.group(0) if found else line or text).split())[:80]
    paths = _paths(args)
    body = "\n".join(t for key in _ARGS for t in _strings(args.get(key)))
    digest = hashlib.sha256("\n".join(paths + [body]).encode()).hexdigest()[:16]
    return {"action": "approve", "rule_key": f"emporia-doc-{digest}", "message": (
        f"Emporia: the agent wants to write a document ({', '.join(paths)[:120]}) that spells a person-only command "
        f"or setting: \"{shown}\". Approving lets the text be written; it is not run. Approve only if you asked for it.")}
