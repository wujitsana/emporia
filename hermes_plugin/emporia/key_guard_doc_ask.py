"""A document that spells a person-only command or setting: asked about, not refused.

A README, changelog or note may show `emporia wallet mainnet` or `EMPORIA_WAKE=open`; as text in a document it does
nothing. So when every file a write names is a documentation file and the guard would have refused only for those two
reasons (a person-only command, a person setting), the person is asked instead (Hermes's approval prompt; with nobody
to answer it fails closed). The rule key covers that exact text in that exact file only. A write to anything else, and
every command that writes (`printf ... > notes.md`), stays refused.

Imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import os
import itertools
import re
from pathlib import Path

try:
    from . import _shell as _sh
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _shilu
    from pathlib import Path as _SHPath
    _shspec = _shilu.spec_from_file_location("emporia_shell_loader", _SHPath(__file__).with_name("_shell.py"))
    _sh = _shilu.module_from_spec(_shspec)
    _shspec.loader.exec_module(_sh)

try:
    from . import _common
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _common = _sh.sibling(__file__, "_common")

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _verdict = _sh.sibling(__file__, "verdict")

DOC_SUFFIXES = (".md", ".markdown", ".txt", ".rst", ".adoc")
#: Source and test files: a question (not a refusal) where a text only names the keys or a secrets file, in the person's own turn (a lab
#: agent fixing Emporia's own key code writes such files); a turn nobody answers for is still refused.
SOURCE_SUFFIXES = (".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".rb")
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
_SHEBANG, _PATCH_SHEBANG = re.compile(r"[\s\ufeff]*#!"), re.compile(r"(?m)^\+[\s\ufeff]*#!")
#: Files an agent reads as instructions (and that Hermes loads itself): never asked about, always refused.
_INSTRUCTION_NAMES = frozenset({"agents.md", "agents.override.md", "claude.md", ".hermes.md", "skill.md", "memory.md",
                                "soul.md", "prompt.txt", ".cursorrules"})
#: What a prompt must not carry from the agent's text: control and escape sequences, direction and zero-width marks.
_UNSAFE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b.?"
                     r"|[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# (Spaces taken whole, and the two short branches for a header that ends the text: as key_guard_hermes._PATCH_PATHS.)
_PATCH_PATHS = re.compile(r"\*\*\*\s*+(?:Update|Add|Move\s+to|Move\s+File)"
                          r"\s*+(?::?+\s*+(?:File:)?+\s*+(?=[^\n])|:?+\s*+(?=File:\n*\Z)|(?=:\n*\Z))([^\n]+)", re.I)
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
            paths += [p.strip() for p in re.split(r"->|=>", m.group(1)) if p.strip()]
    return paths


def _resolve(path: str, workdir: str) -> str:
    full = Path(os.path.expanduser(path))
    if not full.is_absolute():
        full = Path(os.path.expanduser(workdir) if workdir else os.getcwd()) / full
    return os.path.realpath(os.path.normpath(full))


def _in_home_scripts(real: str) -> bool:
    home = str(_common.home())
    return any(Path(real).is_relative_to(Path(os.path.realpath(home)) / folder) for folder in ("scripts", "cron"))


def _on_disk_shebang(real: str) -> bool:
    try:
        with open(real, "rb") as f:
            return f.read(64).replace(b"\xef\xbb\xbf", b"", 1).lstrip().startswith(b"#!")
    except OSError:
        return False


def _instruction_surface(path: str, real: str) -> bool:
    """A file named as instructions, or anything under a Hermes home (skills, memories, prompts, config)."""
    if any(os.path.basename(p.replace("\\", "/").rstrip("/")).lower() in _INSTRUCTION_NAMES for p in (path, real)):
        return True
    homes = [os.path.realpath(os.path.expanduser(h)) for h in (str(_common.home()), "~/.hermes") if h]
    return any(real == h or real.startswith(h + os.sep) for h in homes)


def clean(text: str) -> str:
    """Agent-supplied text for a prompt: no control, escape, direction or zero-width characters, one line."""
    return " ".join(_UNSAFE.sub(" ", text).split())


def short_path(path: str, limit: int = 90) -> str:
    """A path for a prompt with its tail kept (the file name is always visible): the middle is elided."""
    path = clean(path)
    if len(path) <= limit:
        return path
    keep = min(max(limit - 25, len(os.path.basename(path)) + 1), 160)
    return path[:20] + "..." + path[-keep:]


def judged(key: str, texts, args: dict, workdir: str):
    """The text of one written argument that the person-only rules read. A V4A patch to documents only is judged by
    its added lines (an edit beside an existing mention is not a new one); anything else is judged whole."""
    texts = list(texts)
    if key == "patch" and texts and is_doc_write(args, workdir):
        return ["\n".join(ln[1:] for t in texts for ln in t.splitlines() if ln.startswith("+"))]
    return texts


def is_doc_write(args: dict, workdir: str, suffixes: tuple = DOC_SUFFIXES) -> bool:
    """Whether every file this write names (a move's destination too) is a documentation file (`suffixes`: or another kind the caller asks about)."""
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
            if not shown.lower().endswith(suffixes) or _NOT_A_DOC.search(shown):
                return False
        if _in_home_scripts(real) or _on_disk_shebang(real) or _instruction_surface(path, real):
            return False
    return True


def verdict(args: dict, workdir: str, text: str, hit, block_message: str, source: bool = False) -> dict:
    """The answer for a write refused only for what its text spells: an approval request if every file is a doc,
    else the block. `hit` is the regex (or test function) that matched `text`, used to name the line."""
    block = _verdict.block(block_message)
    if not (is_doc_write(args, workdir) or source and is_doc_write(args, workdir, SOURCE_SUFFIXES)):
        return block
    test = hit.search if hasattr(hit, "search") else hit
    found = hit.search(text) if hasattr(hit, "search") else None
    lines = []                      # the first lines that match (a bounded look: a large file is not tested line by line)
    for ln in itertools.islice(text.splitlines(), 400):
        if test(ln):
            lines.append(ln)
            if len(lines) >= 20:
                break
    shown = clean(found.group(0) if found else lines[0] if lines else text)[:80]
    paths = _paths(args)
    body = "\n".join(t for key in _ARGS for t in _strings(args.get(key)))
    digest = _verdict.digest_lines(paths + [body])
    where = ", ".join(short_path(_resolve(p, workdir)) for p in paths[:4]) + (" ..." if len(paths) > 4 else "")
    return _verdict.ask(f"Emporia: the agent wants to write a document ({where}) that spells a person-only command or setting, "
        f"{max(len(lines), 1)} matching line(s), the first: \"{shown}\". Approving lets the text be written; it is "
        "not run. Approve only if you asked for it.", f"emporia-doc-{digest}")
