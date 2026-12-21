"""The key guard's rule about Hermes's own `config.yaml`: an agent's tools do not change Emporia's MCP server entry
(`mcp_servers.emporia`) or turn the plugin off there (`plugins.disabled`, or taking it out of `plugins.enabled`).

The text rules in key_guard.py read what a call *says* (`disabled: [emporia]`); a patch whose new text is only
`enabled: false` says nothing about Emporia, the file it lands in does. So a file-write tool aimed at a config.yaml
is judged by what the file would *be*: the current file is read (Hermes's config, never a `.env`), the write or patch
is applied in memory, both are parsed with a safe YAML loader (ruamel.yaml, else PyYAML), and the call is refused when Emporia's server entry or its
place in the plugin lists differs. The same changes by a terminal command (`sed -i`, `yq -i`, `tee`, a redirect, a
python snippet that writes the file) are refused when the statement names a config.yaml and `mcp_servers`, `emporia`
or `enabled`. A speed bump, as the CLI form is (`guard_connections`): a path built at run time is not read.

Fail closed, for a Hermes profile's config.yaml only: an edit whose result cannot be computed (a hunk that matches
nowhere, an addition with no anchor, a tool shape not known here, neither ruamel.yaml nor PyYAML) or cannot be parsed while the current
file could is refused with `CONFIG_UNCHECKED`. Any other YAML file is judged by the same difference and nothing else.

Which keys count is not written here: `build` reads the rows of `guard_facts.CONFIG_KEYS` (the same rows the CLI rule
and setup's own writers are held to), so a key has one spelling.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import os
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
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _verdict = _sh.sibling(__file__, "verdict")

try:
    from . import _common
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _common = _sh.sibling(__file__, "_common")

try:
    from . import guard_facts as _facts
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    _facts = _sh.sibling(__file__, "guard_facts")

CONFIG_UNCHECKED = (_verdict.text("config.unchecked"))

_MAX_BYTES = 1_000_000          # a config larger than this is not parsed here (a profile's is a few KB)
_NAME = re.compile(r"(?:^|/)config\.ya?ml$", re.I)
_CONFIG = re.compile(r"config\.ya?ml", re.I)
_WRITE_KEYS = ("content", "text", "file_text")
_OLD_KEYS, _NEW_KEYS = ("old_string", "old_str"), ("new_string", "new_str")
_HEADER = re.compile(r"\*\*\*[^\S\n]*+(Update|Add|Delete)[^\S\n]*+File[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)
_MOVE_TO = re.compile(r"\*\*\*[^\S\n]*+Move[^\S\n]*+to[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)
_MOVE_FILE = re.compile(r"\*\*\*[^\S\n]*+Move[^\S\n]*+File[^\S\n]*+:?+[^\S\n]*+([^\n]++)", re.I)


try:
    from ._shell import first_on_line as _first
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _fsilu
    from pathlib import Path as _FSPath
    _fsspec = _fsilu.spec_from_file_location("emporia_shell_for_first", _FSPath(__file__).with_name("_shell.py"))
    _fsmod = _fsilu.module_from_spec(_fsspec)
    _fsspec.loader.exec_module(_fsmod)
    _first = _fsmod.first_on_line


# -- a terminal command ---------------------------------------------------------------------------------------------
_BUDGET = 20_000                # nodes of a value read before it counts as changed (an alias bomb)


class _Unknown(Exception):
    """The result of an edit cannot be worked out."""


class _Cannot(_Unknown):
    """A file that is not read at all (too large, unreadable, no PyYAML): for a profile's config that is no "allow"."""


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


def _at(node, parts: tuple[str, ...]):
    """The value at a row's key in a parsed config, None where there is none. A `*` part gives every name its value
    (names without one are left out, so a new platform with no flag of its own is no change to the flag)."""
    if not parts:
        return node
    if not isinstance(node, dict):
        return None
    if parts[0] == "*":
        found = {k: _at(v, parts[1:]) for k, v in node.items()}
        return {k: v for k, v in found.items() if v is not None}
    return _at(node.get(parts[0]), parts[1:])


class Keys:
    """What the rows of `guard_facts.CONFIG_KEYS` come to, built once (`build`): who a dotted key belongs to, the
    words of a terminal edit that name one, and the part of a parsed config a file edit must leave as it was.

    Every pattern here is one alternation of plain words behind a fixed-width look, read once: linear time."""

    def __init__(self, rows) -> None:
        self.rows = tuple((tuple(str(r["key"]).lower().split(".")), str(r["who"])) for r in rows)
        whos = sorted({who for _, who in self.rows})
        # A row's own words: its last part, and any part with an underscore (`mcp_servers`, `platform_toolsets`).
        # They name the key wherever they stand in a command. The other parts are section names (`memory`,
        # `terminal`, `agent`, `plugins`): plain words of everyday text, so they count only where a key is spelled
        # (`.memory`, `["memory"]`, `memory:` at the start of a line).
        self._words = {who: self._pattern(who, own=True) for who in whos}
        self._sections = {who: self._pattern(who, own=False) for who in whos}

    def _pattern(self, who: str, own: bool) -> re.Pattern | None:
        words = sorted({part for row, w in self.rows if w == who for i, part in enumerate(row)
                        if part != "*" and (i == len(row) - 1 or "_" in part) == own}, key=lambda w: (-len(w), w))
        if not words:
            return None
        alt = "|".join(re.escape(w) for w in words)
        if own:
            return re.compile(rf"\b(?:{alt})\b", re.I)
        return re.compile(rf"(?<=[.'\"\[])(?:{alt})\b|(?:^|(?<=\n))[^\S\n]*+(?:{alt})[^\S\n]*+:", re.I)

    def owner(self, key: str) -> str:
        """Who a dotted key of `hermes config set|unset KEY` belongs to: "emporia" or "person" when it is a row's
        key, lies under one, or is a parent or whole section that holds one; "" for any other key."""
        parts = tuple(p for p in key.replace("\\", "").strip().strip("'\"").strip(".").lower().split("."))
        if not parts or not parts[0]:
            return ""
        found = set()
        for row, who in self.rows:
            if all(r in ("*", p) for r, p in zip(row, parts, strict=False)):     # equal as far as the shorter goes
                found.add(who)
        return "emporia" if "emporia" in found else "person" if found else ""

    def named(self, text: str) -> str:
        """Who the key a text names belongs to, "" when it names none. A key's own word outranks a section word (in
        `.plugins.hook_callback_timeout` the key is the person's, though `plugins` also holds Emporia's lists); at
        the same rank "emporia" comes before "person". Either answer blocks: the rank only picks the message."""
        for patterns in (self._words, self._sections):
            for who in ("emporia", "person"):
                if (pattern := patterns.get(who)) is not None and pattern.search(text):
                    return who
        return ""

    def part(self, doc: dict, who: str) -> tuple:
        """The values of `who`'s rows in a parsed config, in a fixed form: equal before and after an edit, or the edit
        changed one."""
        left = [_BUDGET]
        return tuple(_canon(_at(doc, row), left) for row, w in self.rows if w == who)


def build(rows) -> Keys:
    """The one builder of the config rules: every reader of `CONFIG_KEYS` in the guard goes through it."""
    return Keys(rows)


KEYS = build(_facts.CONFIG_KEYS)
#: A statement that edits a file in place or writes through a redirect (a `>` that is not `2>`, `>&`, `<>`).
_SHELL_EDIT = re.compile(
    r"(?<![<>&\d])>(?![&(])|\btee\b|\bsponge\b|\b(?:mv|cp|install|truncate|dd|rsync|patch|ln)\b|"
    + _first(r"\bsed\b") + r"[^\n]*\s-\w*i|" + _first(r"\bperl\b") + r"[^\n]*\s-\w*i|"
    + _first(r"\byq\b") + r"[^\n]*(?:\s-\w*i|--inplace)")
#: A script that writes a file (read over the whole command: a snippet's `;` is no statement end for it).
_CODE_EDIT = re.compile(r"\bwrite_text\b|\bwrite_bytes\b|\.write\s*\(|\bdump\s*\(|\bsafe_dump\b|"
                        r"\bopen\s*\([^)\n]{0,200}['\"][rbt]{0,2}[wax+][bt+]{0,2}['\"]")


def terminal_edit(args: dict, split, spell) -> str:
    """"server" when a command edits a config.yaml and names one of Emporia's own keys (its server, the plugin lists);
    "person" when it names one of the person's keys instead (`guard_facts.CONFIG_KEYS`); "" for neither."""
    found = ""
    for key in ("command", "cmd", "code", "script"):
        value = args.get(key)
        for text in spell([value]) if isinstance(value, str) else ():
            if not _CONFIG.search(text) or not (whole := KEYS.named(text)):
                continue
            if _CODE_EDIT.search(text):
                if whole == "emporia":
                    return "server"
                found = "person"
            for stmt in split(text):
                if _CONFIG.search(stmt) and _SHELL_EDIT.search(stmt) and (who := KEYS.named(stmt)):
                    if who == "emporia":
                        return "server"
                    found = "person"
    return found


# -- a file-write tool ----------------------------------------------------------------------------------------------
#: Reads a word that goes through a process's folder link as the rest of it from the call's folder, else None
#: (`guard_paths.process_folder`, set by the guard that loads both: this module imports no path code of its own).
folder_link = None
#: Where another process's folder link in a path leads now, else '' (`guard_paths.folder_link_target`, set the same way).
link_target = None


def _reals(path: str, workdir: str) -> list[str]:
    """Where a path leads, both ways it can be read: as it is written (a `..` after a link starts where the link led, as the
    kernel walks it), then with each `..` taken back by name first. They differ only when a link is on the way."""
    base = os.path.expanduser(workdir) if workdir else os.getcwd()
    path = os.path.expanduser(path.strip().replace("\0", ""))
    link = folder_link(path) if folder_link is not None else None
    target = link_target(path) if link is not None and link_target is not None else ""
    full = os.path.join(base, link if link is not None else path)
    return list(dict.fromkeys(([target] if target else []) + [os.path.realpath(full), os.path.realpath(os.path.normpath(full))]))


def _real(path: str, workdir: str) -> str:
    return _reals(path, workdir)[0]


def _named(path: str, workdir: str) -> bool:
    """Whether a path names a config.yaml: by the name, or where it leads by either reading."""
    return bool(_NAME.search(path.strip())) or any(_NAME.search(r) for r in _reals(path, workdir))


def is_profile_file(real: str) -> bool:
    """Whether a resolved path is a Hermes profile's own (the key guard's terminal rule asks this of a config.yaml)."""
    return _is_profile(real)


def _is_profile(real: str) -> bool:
    """A Hermes profile's config: under a Hermes home (`HERMES_HOME`, `~/.hermes`), a `profiles/NAME/` folder or a
    `.hermes` folder."""
    parts = Path(real).parts
    homes = [os.path.realpath(os.path.expanduser(p)) for p in (str(_common.home()), "~/.hermes") if p]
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
        if not any(p and _named(p, workdir) for p in (path, dest)):
            continue
        for real in _reals(path, workdir):
            yield from _v4a_section(verb, real, body, dest, workdir)


def _v4a_section(verb: str, real: str, body: list[str], dest: str | None, workdir: str):
    """The effects of one V4A section on the file one reading of its path leads to."""
    if verb == "delete":
        yield real, None
    elif verb == "add":
        yield real, "\n".join(x[1:] if x.startswith("+") else x for x in body)
    elif verb == "move":
        text = _read(real)
        yield real, None
        for there in _reals(dest, workdir):
            yield there, text
    else:
        text = _read(real) or ""
        for old, new in _hunks(body):
            if not old.strip():                # an addition with no line to anchor it: where it lands is unknown
                raise _Unknown
            text = _replace(text, old, new, False)
        yield real, text
        if dest:
            yield real, None
            for there in _reals(dest, workdir):
                yield there, text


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
def _parser():
    """A safe YAML loader: ruamel.yaml first (the parser Hermes itself uses, and the only one in its own environment: it
    refuses a duplicate key and a second document), else PyYAML, else `_Cannot` (a profile's config is then no "allow")."""
    try:
        from ruamel.yaml import YAML
    except ImportError:
        pass
    else:
        return YAML(typ="safe", pure=True).load
    try:
        import yaml
    except ImportError as e:
        raise _Cannot from e
    return yaml.safe_load


def _load(text: str | None):
    """The parsed config (an empty one for no file); `_Unknown` when it does not parse or is too large."""
    if text is None:
        return {}
    if len(text) > _MAX_BYTES:
        raise _Cannot
    load = _parser()
    try:
        doc = load(text)
    except Exception as e:   # a parse error, a duplicate key, a second document, a bomb: not readable
        raise _Unknown from e
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise _Unknown
    return doc


def _listed(section, key: str) -> bool:
    items = section.get(key) if isinstance(section, dict) else None
    items = items if isinstance(items, (list, tuple)) else [items]
    return any(isinstance(x, str) and (x.strip().lower() == "emporia" or x.strip().lower().endswith("/emporia"))
               for x in items)


def _takes_prefix(name: str) -> bool:
    """A pinned copy of `_common.takes_own_prefix` (held equal by tests/test_review_217_misc.py): a server of this name
    gets tools that start with Emporia's prefix once Hermes sanitizes the name."""
    return ("mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", name).lower() + "__").startswith("mcp__emporia__")


def _emporia(doc: dict) -> tuple:
    """Emporia in a config: its server entries (any spelling of the name, and any server whose sanitized name takes Emporia's tool prefix), whether the plugin is disabled, and whether
    it is in the enabled list."""
    servers = doc.get("mcp_servers")
    left = [_BUDGET]
    entries = sorted(f"{k!r}={_canon(v, left)}" for k, v in servers.items()
                     if isinstance(k, str) and (k.strip().lower() == "emporia" or _takes_prefix(k))) if isinstance(servers, dict) else []
    plugins = doc.get("plugins")
    return tuple(entries), _listed(plugins, "disabled"), _listed(plugins, "enabled")


def _mcp_exec(doc: dict) -> tuple:
    """The command, args and env of every server of a parsed config that has one: a program a server starts is the person's, whichever file door
    changed it (as `hermes config set mcp_servers.X.command` is)."""
    servers = doc.get("mcp_servers")
    if not isinstance(servers, dict):
        return ()
    left = [_BUDGET]
    return tuple(sorted(f"{k!r}={_canon(found, left)}" for k, v in servers.items() if isinstance(v, dict)
                        for found in [{f: v[f] for f in ("command", "args", "env") if f in v}] if found))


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
        if _mcp_exec(current) != _mcp_exec(result):
            return person
        return None if KEYS.part(current, "person") == KEYS.part(result, "person") else person
    except _Unknown:
        return blocked


def _own_paths(args: dict) -> list[str]:
    return [p for key in ("path", "file_path") if isinstance(args.get(key), str) for p in [args[key]]]


def names_config(paths, args: dict, workdir: str) -> bool:
    """Whether a file tool's paths, or a V4A header of its patch, name a config.yaml (by the name, or where a link
    leads): the calls `file_edit` works out."""
    if any(_named(p, workdir) for p in paths):
        return True
    patch = args.get("patch")
    return isinstance(patch, str) and any(m and _NAME.search(m.group(m.lastindex).strip()) for line in patch.split("\n")
                                          for m in (_HEADER.match(line), _MOVE_TO.match(line)))


def file_edit(tool_name: str, args: dict, workdir: str, file_tools, blocked: dict, person: dict | None = None,
              paths: list[str] | None = None) -> dict | None:
    """The block for a file-write tool whose result changes Emporia's entries (`blocked`) or the person's own keys
    (`person`, default `blocked`) in a config.yaml, else None. `paths`: the tool's path arguments under any name
    (`guard_judge.paths_of`: `filename`, `destination`, `paths`, nested ones); by default `path` and `file_path`."""
    person = person or blocked
    if tool_name not in file_tools:
        return None
    unchecked = _verdict.block(CONFIG_UNCHECKED)
    paths = _own_paths(args) if paths is None else list(paths)
    try:
        effects = []
        patch = args.get("patch")
        v4a = isinstance(patch, str) and "***" in patch
        own = set(_own_paths(args))
        for path in paths:
            if v4a and path not in own:
                continue                                 # a path the v4a patch names is read with its hunks below
            if _named(path, workdir):                    # by its name, or where a link leads
                effects += [(real, _simple(args, real)) for real in _reals(path, workdir)]
        if v4a:
            effects += list(_v4a(patch, workdir))
        elif isinstance(patch, str) and patch.strip() and any(_named(p, workdir) for p in paths):
            raise _Unknown
    except _Unknown:
        return unchecked if _any_profile(paths, args, workdir) else None
    for real, new_text in effects:
        if (verdict := _judge(real, new_text, blocked, unchecked, person)):
            return verdict
    return None


def _any_profile(paths: list[str], args: dict, workdir: str) -> bool:
    """Whether a call that could not be worked out is aimed at a profile's config.yaml (its path, or a V4A header)."""
    named = [p for p in paths if _named(p, workdir)]
    patch = args.get("patch")
    if isinstance(patch, str):
        for line in patch.split("\n"):
            for m in (_HEADER.match(line), _MOVE_TO.match(line)):
                if m and _NAME.search(m.group(m.lastindex).strip()):
                    named.append(m.group(m.lastindex).strip())
    return any(_is_profile(r) for p in named for r in _reals(p, workdir))
