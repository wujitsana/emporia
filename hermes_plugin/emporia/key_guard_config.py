"""The key guard's rule about Hermes's own `config.yaml`: an agent's tools do not change Emporia's MCP server entry
(`mcp_servers.emporia`) or turn the plugin off there (`plugins.disabled`, or taking it out of `plugins.enabled`).

The text rules in key_guard.py read what a call *says* (`disabled: [emporia]`); a patch whose new text is only
`enabled: false` says nothing about Emporia, the file it lands in does. So a file-write tool aimed at a config.yaml
is judged by what the file would *be*: the current file is read (Hermes's config, never a `.env`), the write or patch
is applied in memory, both are parsed with `yaml.safe_load`, and the call is refused when Emporia's server entry or its
place in the plugin lists differs. The same changes by a terminal command (`sed -i`, `yq -i`, `tee`, a redirect, a
python snippet that writes the file) are refused when the statement names a config.yaml and `mcp_servers`, `emporia`
or `enabled`. A speed bump, as the CLI form is (`key_guard_hermes.mcp_cli`): a path built at run time is not read.

Fail closed, for a Hermes profile's config.yaml only: an edit whose result cannot be computed (a hunk that matches
nowhere, an addition with no anchor, a tool shape not known here, no PyYAML) or cannot be parsed while the current
file could is refused with `CONFIG_UNCHECKED`. Any other YAML file is judged by the same difference and nothing else.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

CONFIG_UNCHECKED = ("Blocked by Emporia: this edit to a Hermes profile's config.yaml cannot be checked against "
                    "Emporia's own settings (the file would not parse afterward, or the change could not be worked "
                    "out). Make it with `hermes config set` in a terminal, or have your operator edit the file.")

_MAX_BYTES = 1_000_000          # a config larger than this is not parsed here (a profile's is a few KB)
_BUDGET = 20_000                # nodes of a server entry read before it counts as changed (an alias bomb)
_NAME = re.compile(r"(?:^|/)config\.ya?ml$", re.I)
_CONFIG = re.compile(r"config\.ya?ml", re.I)
_WRITE_KEYS = ("content", "text", "file_text")
_OLD_KEYS, _NEW_KEYS = ("old_string", "old_str"), ("new_string", "new_str")
_HEADER = re.compile(r"\*\*\*[^\S\n]*+(Update|Add|Delete)[^\S\n]*+File[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)
_MOVE_TO = re.compile(r"\*\*\*[^\S\n]*+Move[^\S\n]*+to[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)
_MOVE_FILE = re.compile(r"\*\*\*[^\S\n]*+Move[^\S\n]*+File[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)


class _Unknown(Exception):
    """The result of an edit cannot be worked out."""


class _Cannot(_Unknown):
    """A file that is not read at all (too large, unreadable, no PyYAML): for a profile's config that is no "allow"."""


def _first(word: str) -> str:
    """`word`, tried once a line (the text of `_shell.first_on_line`: this file imports nothing)."""
    return rf"(?:^|(?<=[\n]))(?:(?!{word})[^\n])*+{word}"


# -- a terminal command ---------------------------------------------------------------------------------------------
_SERVER_SUBJECT = re.compile(r"\bmcp_servers\b|\bemporia\b|\benabled\b", re.I)
#: The person's own keys of Hermes's config (what the structural compare reads, `_person_part`): the approvals, the
#: background review, the shell hooks and the plugin hook timeout.
_PERSON_SUBJECT = re.compile(r"\bapprovals\b|\bbackground_review\b|\bhooks\b|\bhooks_auto_accept\b|\bhook_callback_timeout\b", re.I)
_SUBJECT = re.compile(_SERVER_SUBJECT.pattern + "|" + _PERSON_SUBJECT.pattern, re.I)
#: A statement that edits a file in place or writes through a redirect (a `>` that is not `2>`, `>&`, `<>`).
_SHELL_EDIT = re.compile(
    r"(?<![<>&\d])>(?![&(])|\btee\b|\bsponge\b|\b(?:mv|cp|install|truncate|dd|rsync|patch|ln)\b|"
    + _first(r"\bsed\b") + r"[^\n]*\s-\w*i|" + _first(r"\bperl\b") + r"[^\n]*\s-\w*i|"
    + _first(r"\byq\b") + r"[^\n]*(?:\s-\w*i|--inplace)")
#: A script that writes a file (read over the whole command: a snippet's `;` is no statement end for it).
_CODE_EDIT = re.compile(r"\bwrite_text\b|\bwrite_bytes\b|\.write\s*\(|\bdump\s*\(|\bsafe_dump\b|"
                        r"\bopen\s*\([^)\n]{0,200}['\"][rbt]{0,2}[wax+][bt+]{0,2}['\"]")


def terminal_edit(args: dict, split, spell) -> str:
    """"server" when a command edits a config.yaml and names Emporia's server, the plugin or an `enabled` flag; "person"
    when it names the approvals, the background review, the hooks or the hook timeout instead; "" for neither."""
    found = ""
    for key in ("command", "cmd", "code", "script"):
        value = args.get(key)
        for text in spell([value]) if isinstance(value, str) else ():
            if not _CONFIG.search(text) or not _SUBJECT.search(text):
                continue
            if _CODE_EDIT.search(text) and _SUBJECT.search(text):
                if _SERVER_SUBJECT.search(text):
                    return "server"
                found = "person"
            for stmt in split(text):
                if _CONFIG.search(stmt) and _SUBJECT.search(stmt) and _SHELL_EDIT.search(stmt):
                    if _SERVER_SUBJECT.search(stmt):
                        return "server"
                    found = "person"
    return found


# -- a file-write tool ----------------------------------------------------------------------------------------------
def _real(path: str, workdir: str) -> str:
    base = os.path.expanduser(workdir) if workdir else os.getcwd()
    return os.path.realpath(os.path.normpath(os.path.join(base, os.path.expanduser(path.strip().replace("\0", "")))))


def _is_profile(real: str) -> bool:
    """A Hermes profile's config: under a Hermes home (`HERMES_HOME`, `~/.hermes`), a `profiles/NAME/` folder or a
    `.hermes` folder."""
    parts = Path(real).parts
    homes = [os.path.realpath(os.path.expanduser(p)) for p in (os.environ.get("HERMES_HOME"), "~/.hermes") if p]
    return "profiles" in parts or ".hermes" in parts or any(real.startswith(h.rstrip(os.sep) + os.sep) for h in homes)


def _read(real: str) -> str | None:
    """The file's text, None when there is no such file. An unreadable or oversized file raises `_Unknown`."""
    if not os.path.exists(real):
        return None
    try:
        if os.path.getsize(real) > _MAX_BYTES:
            raise _Cannot
        return Path(real).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        raise _Cannot from e


def _replace(text: str, old: str, new: str, every: bool) -> str:
    """`text` with `old` replaced by `new`: exactly, else line by line with each line's outer spaces ignored (Hermes
    matches loosely too), the new lines moved by the indent the old ones differed by. `_Unknown` when it matches nowhere."""
    if not old:
        raise _Unknown
    if old in text:
        return text.replace(old, new) if every else text.replace(old, new, 1)
    lines, olines = text.split("\n"), old.strip("\n").split("\n")
    want, bare = [x.strip() for x in olines], [x.strip() for x in lines]
    for i in range(len(lines) - len(want) + 1):
        if bare[i] == want[0] and bare[i:i + len(want)] == want:
            shift = (len(lines[i]) - len(lines[i].lstrip())) - (len(olines[0]) - len(olines[0].lstrip()))
            fresh = [(" " * shift + x) if shift > 0 and x.strip() else x[max(0, -shift):] if shift < 0 else x
                     for x in new.strip("\n").split("\n")]
            return "\n".join(lines[:i] + fresh + lines[i + len(want):])
    raise _Unknown


def _hunks(body: list[str]):
    """The (old, new) texts of a V4A update's hunks: a ` ` line is in both, `-` in the old, `+` in the new."""
    old: list[str] = []
    new: list[str] = []
    for line in [*body, "@@"]:
        if line.startswith("@@"):
            if old or new:
                yield "\n".join(old), "\n".join(new)
            old, new = [], []
        elif line.startswith("-"):
            old.append(line[1:])
        elif line.startswith("+"):
            new.append(line[1:])
        elif not line.startswith("***"):
            old.append(line[1:] if line.startswith(" ") else line)
            new.append(line[1:] if line.startswith(" ") else line)


def _v4a(patch: str, workdir: str):
    """The effects of a V4A patch on config files: (real path, new text or None for gone, text computed from the
    file or None when not needed). A path that is no config file is skipped (its text is not read)."""
    sections: list[list] = []                      # [verb, path, [body lines], move-to]
    for line in patch.split("\n"):
        if (m := _HEADER.match(line)):
            sections.append([m.group(1).lower(), m.group(2).strip(), [], None])
        elif (m := _MOVE_TO.match(line)) and sections:
            sections[-1][3] = m.group(1).strip()
        elif (m := _MOVE_FILE.match(line)):
            source, _, target = m.group(1).replace("=>", "->").partition("->")
            sections.append(["move", source.strip(), [], target.strip()])
        elif sections and not line.startswith("*** "):
            sections[-1][2].append(line)
    for verb, path, body, dest in sections:
        names = [p for p in (path, dest) if p and (_NAME.search(p) or _NAME.search(_real(p, workdir)))]
        if not names:
            continue
        real = _real(path, workdir)
        if verb == "delete":
            yield real, None
        elif verb == "add":
            yield real, "\n".join(x[1:] if x.startswith("+") else x for x in body)
        elif verb == "move":
            text = _read(real)
            yield real, None
            yield _real(dest, workdir), text
        else:
            text = _read(real) or ""
            for old, new in _hunks(body):
                if not old.strip():                # an addition with no line to anchor it: where it lands is unknown
                    raise _Unknown
                text = _replace(text, old, new, False)
            yield real, text
            if dest:
                yield real, None
                yield _real(dest, workdir), text


def _simple(args: dict, real: str) -> str | None:
    """What `path` would hold after a `write_file`, a `patch` in replace mode, or an editor's `create`, `str_replace`
    or `insert`; None for a call that changes nothing (`view`). `_Unknown` for a shape not known here."""
    command = str(args.get("command") or "").lower()
    if command in ("view", "undo_edit"):
        return _read(real)
    old = next((args[k] for k in _OLD_KEYS if isinstance(args.get(k), str)), None)
    new = next((args[k] for k in _NEW_KEYS if isinstance(args.get(k), str)), None)
    full = next((args[k] for k in _WRITE_KEYS if isinstance(args.get(k), str)), None)
    if old is not None and new is not None:
        return _replace(_read(real) or "", old, new, bool(args.get("replace_all")))
    if full is not None and old is None:
        return full
    line = args.get("insert_line")
    if command == "insert" and new is not None and isinstance(line, int) and not isinstance(line, bool):
        lines = (_read(real) or "").split("\n")
        return "\n".join([*lines[:max(line, 0)], new, *lines[max(line, 0):]])
    raise _Unknown


# -- what Emporia is in a config --------------------------------------------------------------------------------------
def _load(text: str | None):
    """The parsed config (an empty one for no file); `_Unknown` when it does not parse or is too large."""
    if text is None:
        return {}
    if len(text) > _MAX_BYTES:
        raise _Cannot
    try:
        import yaml
    except ImportError as e:
        raise _Cannot from e
    try:
        doc = yaml.safe_load(text)
    except Exception as e:   # a parse error, a bomb: not readable
        raise _Unknown from e
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise _Unknown
    return doc


def _canon(value, left: list[int]) -> str:
    """A value as text, in a fixed order; the node count left runs out on an alias bomb (`_Unknown`)."""
    left[0] -= 1
    if left[0] < 0:
        raise _Unknown
    if isinstance(value, dict):
        return "{" + ",".join(f"{_canon(k, left)}:{_canon(v, left)}" for k, v in sorted(value.items(), key=lambda kv: repr(kv[0]))) + "}"
    if isinstance(value, (list, tuple, set)):
        return "[" + ",".join(_canon(v, left) for v in value) + "]"
    return repr(value)


def _listed(section, key: str) -> bool:
    items = section.get(key) if isinstance(section, dict) else None
    items = items if isinstance(items, (list, tuple)) else [items]
    return any(isinstance(x, str) and (x.strip().lower() == "emporia" or x.strip().lower().endswith("/emporia"))
               for x in items)


def _emporia(doc: dict) -> tuple:
    """Emporia in a config: its server entries (any spelling of the name), whether the plugin is disabled, and whether
    it is in the enabled list."""
    servers = doc.get("mcp_servers")
    left = [_BUDGET]
    entries = sorted(f"{k!r}={_canon(v, left)}" for k, v in servers.items()
                     if isinstance(k, str) and k.strip().lower() == "emporia") if isinstance(servers, dict) else []
    plugins = doc.get("plugins")
    return tuple(entries), _listed(plugins, "disabled"), _listed(plugins, "enabled")


def _person_part(doc: dict) -> tuple:
    """What a person alone sets in a config: `approvals` (Hermes answers an "approve" verdict by itself with
    `approvals.mode: off`), `hooks` and `hooks_auto_accept` (commands run at each tool call, accepted without a
    question), `auxiliary.background_review` (what a stranger's text may leave in memory) and
    `plugins.hook_callback_timeout` (how long a guard may take before Hermes goes on without it)."""
    left = [_BUDGET]
    aux, plugins = doc.get("auxiliary"), doc.get("plugins")
    return (_canon(doc.get("approvals"), left), _canon(doc.get("hooks"), left), _canon(doc.get("hooks_auto_accept"), left),
            _canon(aux.get("background_review") if isinstance(aux, dict) else None, left),
            _canon(plugins.get("hook_callback_timeout") if isinstance(plugins, dict) else None, left))


def _judge(real: str, new_text: str | None, blocked: dict, unchecked: dict, person: dict) -> dict | None:
    """The block when `real`, becoming `new_text` (None: gone), changes Emporia's entries (`blocked`) or the person's own
    keys (`person`); else None. A profile's config that cannot be read, or whose result cannot be, is `unchecked`."""
    profile = _is_profile(real)
    try:
        current = _load(_read(real))
    except _Cannot:
        if profile:
            return unchecked
        current = None
    except _Unknown:
        current = None
    try:
        result = _load(new_text)
    except _Cannot:
        return unchecked if profile else None
    except _Unknown:
        return unchecked if profile and current is not None else None
    try:
        if current is None:                        # the file as it is could not be parsed: only what the result holds counts
            current = {}
        if _emporia(current) != _emporia(result):
            return blocked
        return None if _person_part(current) == _person_part(result) else person
    except _Unknown:
        return blocked


def file_edit(tool_name: str, args: dict, workdir: str, file_tools, blocked: dict, person: dict | None = None) -> dict | None:
    """The block for a file-write tool whose result changes Emporia's entries (`blocked`) or the person's own keys
    (`person`, default `blocked`) in a config.yaml, else None."""
    person = person or blocked
    if tool_name not in file_tools:
        return None
    unchecked = {"action": "block", "message": CONFIG_UNCHECKED}
    paths = [p for key in ("path", "file_path") if isinstance(args.get(key), str) for p in [args[key]]]
    try:
        effects = []
        for path in paths:
            real = _real(path, workdir)
            if _NAME.search(path.strip()) or _NAME.search(real):     # by its name, or where a link leads
                effects.append((real, _simple(args, real)))
        patch = args.get("patch")
        if isinstance(patch, str) and "***" in patch:
            effects += list(_v4a(patch, workdir))
        elif isinstance(patch, str) and patch.strip() and any(_NAME.search(p.strip()) or _NAME.search(_real(p, workdir))
                                                               for p in paths):
            raise _Unknown
    except _Unknown:
        return unchecked if _any_profile(paths, args, workdir) else None
    for real, new_text in effects:
        if (verdict := _judge(real, new_text, blocked, unchecked, person)):
            return verdict
    return None


def _any_profile(paths: list[str], args: dict, workdir: str) -> bool:
    """Whether a call that could not be worked out is aimed at a profile's config.yaml (its path, or a V4A header)."""
    named = [p for p in paths if _NAME.search(p.strip()) or _NAME.search(_real(p, workdir))]
    patch = args.get("patch")
    if isinstance(patch, str):
        for line in patch.split("\n"):
            for m in (_HEADER.match(line), _MOVE_TO.match(line)):
                if m and _NAME.search(m.group(m.lastindex).strip()):
                    named.append(m.group(m.lastindex).strip())
    return any(_is_profile(_real(p, workdir)) for p in named)
