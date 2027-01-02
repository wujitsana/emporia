"""Paths against the protected places (design sections 1.3 and 2.3): one function says which places a word can name.

names(value, homes, cwd) takes a word value (shell_words.Value: spelled, finite, or a pattern with unknown pieces) and answers a
list of Hit(place, how):

* place: keys (the keys folder, wallet and encryption key files, the signer's files, the console's socket), secrets (a Hermes
  home's .env and auth.json, a file by name only when it lies in a Hermes home), config, jobs, data (the rows of
  guard_facts.PLACES), plugin (the plugin's own folder), scripts (Emporia's scheduled-job scripts), startup (a shell startup
  file).
* how: names (the word is the place or a path under it), above (the word is a folder that holds it: the home, ~, /),
  glob (an unspelled or glob word that could be either), hint (a word whose start a variable hides but whose end gives it
  away: $X/config.yaml).

Whole components, never a substring: my-keys and keys.md are not the keys folder. Case is folded, . and .. and repeated
slashes are resolved, a relative path starts at the working folder when the call has one. A path is read twice, as it is
spelled (.. taken back by name) and where it leads on this disk (_physical: a .. after a link starts where the link led),
and a word through a process's folder link is read from the call's folder (link_readings); every finding of either is kept.
A word through a piece nobody can resolve (a glob, an unknown piece, an open descriptor) and then .. names the place UNREAD. Every cap is a count. Self-contained
(stdlib and the sibling rows only).
"""

from __future__ import annotations

import fnmatch
import functools
import os
from typing import NamedTuple

try:
    from . import guard_facts as facts
    from . import guard_reach as reach
    from . import shell_words as sw
except ImportError:                                           # loaded as bare files (the key guard's own loader)
    import importlib.util
    import pathlib
    import sys

    def _sibling(name: str):
        if name in sys.modules:
            return sys.modules[name]
        path = pathlib.Path(__file__).with_name(name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    facts, reach, sw = _sibling("guard_facts"), _sibling("guard_reach"), _sibling("shell_words")

WILD = "\x00"
MAX_CANDIDATES = 512
#: The place rows to judge by: None is guard_facts.PLACES (Hermes's own hook); a host that is not Hermes sets its own rows (some with
#: absolute folders, "abs"), as the neutral guard entry does through key_guard.PLACE_ROWS.
ROWS = None


def rows() -> tuple:
    return facts.PLACES if ROWS is None else ROWS
GLOB = "*?["


class Hit(NamedTuple):
    place: str
    how: str


#: The place of a word the guard cannot place: it goes through a piece nobody can resolve from the text (a glob, an unknown
#: piece, an open descriptor) and then `..`. No row: the rules ask (guard_rules._finding).
UNREAD = "unread"


PROC = "/" + "proc"                                   # from parts: Hermes's install scan reads the spelled folder


# -- the rows: whole components, * is one component of any name. Names that a scan reads in this file are built from parts.
GATEWAY_TOKENS = "gateway-connection-" + "tokens.json"                # Hermes 1.0.6: the remote gateways' tokens, in the root
SECRET_NAMES = (".env", "auth.json", GATEWAY_TOKENS)
SECRET_SKIP = ("example", "sample", "template", "dist")              # .env.example is a document
KEY_SUFFIXES = (".priv", ".x25519.priv", ".x25519.retired", ".secp256k1", ".ed25519")
KEY_BASENAMES = ("x402.secp256k1", "x402.ed25519", "x402.phrase", "relay_operator.secp256k1", "_relay_jwt_secret", "admin.token",
                 "console.sock", "fee_addresses.json")
KEY_TAILS = ((".hermes", "keys"), (".env-backups",), (".emporia-signer",), ("profiles", ".signer"), (".metamask",),
             ("emporia-console",), ("plugin-data", "emporia", "console"), ("agents", "*", "keys"), ("backends", "*.secret"))
PLUGIN_TAIL = ("plugins", "emporia")
SCRIPT_FOLDER = "scripts"
SCRIPT_NAMES = ("emporia_rounds_gate.py", "emporia_notices.py")
SCRIPT_BASE_HINTS = ("emporia",)
STARTUP_NAMES = tuple("." + n for n in ("bash" + "rc", "bash_" + "profile", "bash_" + "login", "bash_" + "aliases", "bash_" + "logout",
                                        "pro" + "file", "zsh" + "rc", "z" + "profile", "zsh" + "env", "zlog" + "in", "zlog" + "out",
                                        "k" + "shrc", "mk" + "shrc", "sh" + "rc", "bash_" + "functions", "input" + "rc"))   # (inputrc: a key typed into a shell)
STARTUP_TAILS = ((".config", "fish", "config.fish"), ("etc", "pro" + "file"), ("etc", "bash." + "bash" + "rc"), ("etc", "zshenv"),
                 ("etc", "z" + "profile"), ("etc", "zsh" + "rc"), ("etc", "environment"), ("etc", "pro" + "file.d"))
STARTUP_FOLDERS = (("etc", "pro" + "file.d"), (".config", "fish", "conf.d"), (".config", "systemd", "user"), (".config", "autostart"),
                   (".config", "environment.d"))                       # a folder whose every file something starts on its own: any file inside counts
PYTHON_STARTUP = ("user" + "customize.py", "site" + "customize.py")      # the interpreter imports these on every start, like a shell's startup file
PYTHON_LIBS = ("site-packages", "dist-packages")                         # ... and every *.pth in these (a line of one that starts with import runs)


def _fold(text: str) -> str:
    return text.casefold()


def components(text: str, base: str = "") -> list[str]:
    """The components of a path as the filesystem reads it: ., .. and empty parts resolved, a relative path under base."""
    parts = text.split("/")
    if not text.startswith("/") and base:
        parts = base.split("/") + parts
    sw.spend(1 + len(parts))
    out: list[str] = []
    for p in parts:
        if p in ("", "."):
            continue
        if p == "..":
            if out and out[-1] != WILD:
                out.pop()
            continue
        out.append(_fold(p).rstrip("\r\t\v\f"))               # a carriage return ends a printed name as a blank does
        if out[-1] == "root" and _process_link(out) and out[1] != WILD:
            out = []                                           # the root link of a process is the root: what follows it (and a `..`) starts there
    return out


#: The names under which the kernel shows a process its own folder: any other (a number, `$$`, a variable) may be another process.
OWN_PROCESS = ("self", "thread-self")


def _process_link(out: list[str]) -> bool:
    """Whether folded parts end at a link the kernel keeps for a process or one of its threads: proc/<process>/<link>,
    proc/<process>/task/<thread>/<link>."""
    return out[0] == "proc" and (len(out) == 3 or (len(out) == 5 and out[2] == "task"))


#: The names the kernel and the device folder give a link the guard cannot follow from a path alone: a process's folder, its
#: root, its open descriptors, and the three standard streams (links to descriptors 0 to 2).
_STREAMS = ("stdin", "stdout", "stderr")
MAX_LINK_DEPTH = 3


def _may_be(comp: str, name: str) -> bool:
    """Whether a folded path part is the name, or a glob or an unknown piece that can be it (`c*`, `[c]wd`, `$X`)."""
    return comp == name or (_is_glob(comp) and _fn(name, comp.replace(WILD, "*")))


def link_readings(text: str) -> tuple[list[tuple[str, str, bool]], bool]:
    """How an absolute word reads when it goes through a link no path spells out. Each reading is (kind, rest, own):

    * "folder": a process's folder link (`cwd`): rest is read from the folder the call runs in, or (not own: the process is
      a number, `$$`, a variable) another process's;
    * "root": a process's root link reached through a glob (a spelled one is read by components): rest is an absolute path;
    * "open": an open descriptor (`fd/N` of a process or a thread, the device folder's `fd/N`, a standard stream): rest
      starts in a folder only the running process knows.

    rest is the remainder of the word as a relative path ("." when nothing follows). A part of the link's own path may be
    a glob or an unknown piece that can be the name (`c*` for `cwd`): then the word may also be what it spells, and the
    second answer is False (the spelled reading stands beside these). ([], False) for any other word."""
    if not text.startswith("/"):
        return [], False
    parts = text.split("/")
    out: list[str] = []
    found: list[tuple[str, str, bool]] = []
    for i, p in enumerate(parts):
        if p in ("", "."):
            continue
        if p == "..":
            del out[-1:]
            continue
        out.append(_fold(p))
        n = len(out)
        proc, dev = _may_be(out[0], "proc"), _may_be(out[0], "dev")
        if n > 6 or not (proc or dev):
            break
        kind, names = "", ()
        thread = proc and n >= 3 and _may_be(out[2], "task")
        if proc and (n == 3 or (n == 5 and thread)):
            kind = "folder" if _may_be(out[-1], "cwd") else "root" if _may_be(out[-1], "root") else ""
            names = (out[0], out[-1]) if n == 3 else (out[0], out[2], out[-1])
        if not kind and proc and ((n == 4 and _may_be(out[2], "fd")) or (n == 6 and thread and _may_be(out[4], "fd"))):
            kind, names = "open", ((out[0], out[2]) if n == 4 else (out[0], out[2], out[4]))
        if not kind and dev and ((n == 3 and _may_be(out[1], "fd")) or (n == 2 and any(_may_be(out[1], s) for s in _STREAMS))):
            kind, names = "open", (out[0], out[1])
        if not kind:
            continue
        spelled = not any(_is_glob(c) for c in names)
        if kind == "root" and spelled:
            out = []                                           # (as components reads it: what follows starts at the root)
            continue
        rest = "/".join(parts[i + 1:])
        found.append((kind, "./" + rest if rest.strip("/") else ".", proc and out[1] in OWN_PROCESS))
        if spelled:
            return found[-1:], True                            # the link is spelled: the word is this and nothing else
    return found, False


def process_folder(text: str) -> tuple[str, bool] | None:
    """An absolute word that goes through the spelled folder link of a process (the `cwd` beside the `root` that components
    reads), as (the rest of it as a relative path, "." when nothing follows; whether the process is the caller itself). The link
    leads to the folder the call runs in, or to another process's, never to the path it spells. None for any other word."""
    found, only = link_readings(text)
    if only and found[0][0] == "folder":
        return found[0][1], found[0][2]
    return None


def folder_link_target(text: str) -> str:
    """Where another process's folder link in an absolute word leads now, or ''. The rest of such a word is read from the call's
    folder (`process_folder`), but a numbered process's link leads to that process's folder, which can be anywhere, the Hermes
    home among them (12-21 audit: a `workdir` of such a link, then reading a secrets file by its bare name). Judge both. The
    caller's own link (`self`) is the call's folder; a process that does not exist, or a link this process may not read,
    gives ''."""
    link = process_folder(text)
    if link is None or link[1]:
        return ""
    try:
        real = os.path.realpath(text)
    except (OSError, ValueError):
        return ""
    return real if real != os.path.normpath(text) else ""


def _fn(name: str, pattern: str) -> bool:
    """fnmatch of one name, counted against the call's work bound. A pattern longer than sw.MAX_WORD is not matched: turning
    one into a matcher costs its length squared (a word of thirty thousand stars took seconds), and no path is that long, so
    the call is one the guard does not read to its end."""
    if len(pattern) > sw.MAX_WORD:
        sw.give_up()
    sw.spend(4 + (len(name) + len(pattern)) // 16)
    return fnmatch.fnmatchcase(name, pattern)


def _is_glob(comp: str) -> bool:
    return "*" in comp or "?" in comp or "[" in comp or WILD in comp          # (GLOB and WILD, as plain tests: read for every part)


def _all_wild(comp: str) -> bool:
    return comp.replace(WILD, "").replace("*", "") == ""


def _match(comp: str, row: str) -> bool:
    """One component against one row component (* any, an fnmatch of the whole component otherwise)."""
    sw.spend(2)
    if row == "*":
        return True
    if _is_glob(comp):
        return _fn(row, comp.replace(WILD, "*")) or _fn(comp.replace(WILD, "*"), row)
    if "*" in row or "?" in row or "[" in row:
        return _fn(comp, row)
    return comp == row


def _has_tail(comps: list[str], tail: tuple, folder: bool = True) -> bool:
    """Whether comps holds tail as consecutive components (anywhere when folder, at the end otherwise)."""
    n = len(tail)
    if len(comps) < n:
        return False
    if n == 1:                                   # one name is no shape: emporia* in a project folder is not the console's folder
        return any(c == tail[0] for c in comps[-1:] if not folder) or (folder and tail[0] in comps)
    starts = range(len(comps) - n + 1) if folder else (len(comps) - n,)
    for s in starts:
        if not _match(comps[s], tail[0]):
            continue                                  # (the first part decides almost every start: no generator for the rest)
        if all(_match(comps[s + k], tail[k]) for k in range(n)):
            known = sum(1 for k in range(n) if not _all_wild(comps[s + k]) and (tail[k] != "*" or comps[s + k] == "*"))
            if known >= min(2, n) or (known and ".hermes" in tail and comps[s + tail.index(".hermes")] == ".hermes"):
                return True             # (a star beside a plain .hermes can be the folder that follows it)
    return False


class Homes:
    """The Hermes homes a process may be in, as component lists: the roots a place is searched under."""

    def __init__(self, homes: dict | None = None) -> None:
        homes = homes or {}
        self.home = _fold(homes.get("HOME") or "")
        paths = [homes.get("HERMES_HOME") or "", (homes.get("HOME") or "") + "/.hermes" if homes.get("HOME") else ""]
        paths += [_real(p) for p in paths]                   # and where each really is: a link's target is read there (_physical)
        self.hermes = [components(p) for p in dict.fromkeys(paths) if p and WILD not in p]
        roots: list[list[str]] = []
        for h in self.hermes:
            roots.append(h)
            if h[-2:] == ["home", ".hermes"]:
                roots.append(h[:-2])
            if "profiles" in h:
                i = max(k for k, c in enumerate(h) if c == "profiles")
                roots += [h[:i], h[:i + 1] + ["*"], h[:i + 1] + ["*", "home", ".hermes"]]
        self.roots = [list(r) for r in {tuple(r) for r in roots}][:MAX_CANDIDATES]
        kd = [d for d in (homes.get("KEYS_DIRS") or ()) if d and WILD not in d]
        self.keys_dirs = list(dict.fromkeys(kd + [_real(d) for d in kd]))

    def places(self) -> list[tuple[str, list[str], bool]]:
        """(place, absolute components, folder) for every row of guard_facts.PLACES under every root."""
        out = []
        for row in rows():
            for root in self.roots:
                for at in row["at"]:
                    out.append((row["place"], root + at.split("/"), row["folder"]))
            for path in row.get("abs") or ():
                out.append((row["place"], components(path), row["folder"]))
        for path in self.keys_dirs:
            out.append(("keys", components(path), True))
        for root in self.roots:
            out.append(("keys", root + ["keys"], True))                          # a keys folder beside the config of a home
            out.append(("scripts", root + [SCRIPT_FOLDER], False))              # the folder itself (moved, removed, linked), not a new file in it
            out += [("scripts", root + [SCRIPT_FOLDER, name], False) for name in SCRIPT_NAMES]
            out.append(("plugin", root + list(PLUGIN_TAIL), True))
            for name in SECRET_NAMES:
                out.append(("secrets", root + [name], False))
        return out[:MAX_CANDIDATES * 4]


def _place_of_tails(comps: list[str]) -> list[str]:
    """The places a concrete path names by its own tail, wherever the home is."""
    out: list[str] = []
    for row in rows():
        for tail in row["tails"]:
            parts = tuple(tail.split("/"))
            if _has_tail(comps, parts, folder=row["folder"]) if row["folder"] else _has_tail(comps, parts, folder=False):
                out.append(row["place"])
                break
    return out


def _secret_name(comp: str) -> bool:
    if comp in ("auth.json", GATEWAY_TOKENS):
        return True
    if comp == ".env":
        return True
    if comp.startswith(".env."):
        return comp[5:] not in SECRET_SKIP and not comp.endswith(SECRET_SKIP)
    return False


def _in_hermes_home(comps: list[str], homes: Homes) -> bool:
    """Whether the folder holding the last component is a Hermes home: a known one, a .hermes, a profiles/NAME or a profile's
    home/.hermes."""
    parent = comps[:-1]
    if any(parent == h for h in homes.hermes):
        return True
    if parent[-1:] == [".hermes"]:
        return True
    if len(parent) >= 2 and parent[-2] == "profiles":
        root = parent[:-2]                       # a project's own profiles/NAME/.env is its own: Hermes's lies under a root the process knows
        return root in homes.roots or root[-1:] == [".hermes"] or WILD in "".join(root)
    return parent[-2:] == ["home", ".hermes"] or any(parent == r for r in homes.roots if "*" not in r)


#: The folder these modules were loaded from: under it nothing is written by an agent's tool (above it, a command on a parent is no plugin write).
OWN_FOLDER = components(os.path.realpath(os.path.dirname(os.path.abspath(__file__))))


def _concrete(comps: list[str], homes: Homes, workdir: str) -> list[Hit]:
    hits: list[Hit] = []
    if not comps:
        return [Hit(p, "above") for p in ("keys", "secrets", "config", "jobs", "data")]
    last = comps[-1]
    for place in _place_of_tails(comps):
        hits.append(Hit(place, "names"))
    for place, absolute, folder in homes.places():
        n, lim, m = len(absolute), min(len(comps), len(absolute)), 0
        while m < lim and (comps[m] == absolute[m] or _match(comps[m], absolute[m])):
            m += 1                                       # the parts matched, walked once (plain equal parts never reach the matcher)
        if len(comps) >= n and m == n:
            if folder or len(comps) == n:
                hits.append(Hit(place, "names"))
        elif len(comps) < n and m == len(comps):
            hits.append(Hit(place, "above"))
    if _secret_name(last) and _in_hermes_home(comps, homes):
        hits.append(Hit("secrets", "names"))
    if any(_has_tail(comps, t) for t in KEY_TAILS) or last in KEY_BASENAMES or any(last.endswith(s) for s in KEY_SUFFIXES) \
            and not last.endswith((".env.priv",)):
        if last != ".priv" or len(comps) > 1:
            hits.append(Hit("keys", "names"))
    own = OWN_FOLDER
    if own and len(comps) >= len(own) and comps[:len(own)] == own:
        hits.append(Hit("plugin", "names"))                         # the folder this code runs from (a checkout or an install), whatever it is called
    if comps[-1:] == [".hermes"] or comps[-1:] == ["profiles"]:
        hits += [Hit(p, "above") for p in ("keys", "secrets")]
    if len(comps) >= 2 and comps[-2] == ".hermes" and comps[-1] in ("plugins",):
        hits.append(Hit("plugin", "above"))
    if _has_tail(comps, PLUGIN_TAIL):
        hits.append(Hit("plugin", "names"))
    if len(comps) >= 3 and comps[-2] == SCRIPT_FOLDER and comps[-1] in SCRIPT_NAMES and _in_hermes_home(comps[:-1], homes):
        hits.append(Hit("scripts", "names"))
    if _is_startup(comps):
        hits.append(Hit("startup", "names"))
    if len(comps) <= 3 and not any(h.how == "above" for h in hits):
        # /, /opt, the home, /opt/data: a folder that holds a home
        for place, absolute, _ in homes.places():
            if place in ("keys", "secrets", "config", "jobs", "data") and len(absolute) > len(comps) and absolute[:len(comps)] == comps:
                hits.append(Hit(place, "above"))
    return _unique(hits)


def _is_startup(comps: list[str]) -> bool:
    if comps and (comps[-1] in STARTUP_NAMES or comps[-1] in PYTHON_STARTUP):
        return True
    if comps and comps[-1].endswith(".pth") and any(c in PYTHON_LIBS for c in comps[:-1]):
        return True
    return any(_has_tail(comps, t, folder=t in STARTUP_FOLDERS) for t in (*STARTUP_TAILS, *STARTUP_FOLDERS)) or bool(comps and comps[-1].startswith("hermes-snap-") and comps[-1].endswith(".sh"))


def _unique(hits: list[Hit]) -> list[Hit]:
    seen: dict = {}
    for h in hits:
        seen.setdefault((h.place, h.how), h)
    return list(seen.values())


def _glob_comp(pcomp: str, ccomp: str) -> bool:
    """A glob component against a concrete or row component: as the shell reads it (* and ? skip a leading dot)."""
    if ccomp == "*":
        return True
    if pcomp[:1] in "*?[" and ccomp[:1] == ".":
        return False
    return _fn(ccomp, pcomp)


def _norm_probe(probe: str) -> str:
    """A probe with its `.` and empty parts dropped and each `name/..` taken back, as the kernel walks a path (`~/.h*/.`,
    `./.h*/k*/*`, `~/x/../.h*`); a relative probe's first part (a folder nobody can name) is never taken back."""
    lead = "/" if probe.startswith("/") else ""
    out: list[str] = []
    for c in probe.split("/"):
        if c in ("", "."):
            continue
        if c == ".." and out and out[-1] != ".." and (lead or len(out) > 1):
            out.pop()
        elif not (c == ".." and lead and not out):          # /.. is /
            out.append(c)
    return lead + "/".join(out)


def _unrelated(probe: str, absolute: list[str]) -> bool:
    """True only when a shell glob (slash_free: only glob signs, each inside one part) at a known absolute probe cannot name
    the place, anything inside it, or any folder above it: compared part by part, as a shell expands it, one part differs.
    `ls ~/*.md` names no keys; `~/.h*` is above them and is read whole as before (a star may match a dot name, as under
    dotglob). A probe with `.` or `..` parts, or that is not absolute, is never ruled out here."""
    if not probe.startswith("/"):
        return False
    want = probe.split("/")[1:]
    if any(c in ("", ".", "..") for c in want):
        return False
    return any(not _fn(a, w) for a, w in zip(absolute, want, strict=False))


def _inside_folder(probe: str, absolute: list[str]) -> bool:
    """Whether a pattern names something inside a folder: its leading parts match the folder's, part by part (a star matches one
    part here; the whole-path match above covers a star that crosses a slash), and it goes deeper."""
    pcomps = [c for c in probe.split("/") if c]
    n = len(absolute)
    return len(pcomps) > n and all(_glob_comp(pcomps[i], absolute[i]) or pcomps[i] == absolute[i] for i in range(n))


def _by_components(pcomps: list[str], homes: Homes) -> list[Hit]:
    """A glob with no unknown piece, component by component against every place (no * crosses a slash, none matches a dotfile)."""
    hits: list[Hit] = []
    for place, absolute, folder in homes.places():
        n, m = len(absolute), len(pcomps)
        k = min(n, m)
        if not all(_glob_comp(pcomps[i], absolute[i]) for i in range(k)):
            continue
        if m >= n and (folder or m == n):
            hits.append(Hit(place, "glob"))
        elif m < n and place in ("keys", "secrets", "config", "jobs", "data"):
            hits.append(Hit(place, "above"))
    return hits


def _pattern(text: str, homes: Homes, workdir: str, slash_free: bool = False) -> list[Hit]:
    """An unspelled or glob word: the places it can name. An unknown piece ($X) may hold a slash; a glob star does not. An
    unknown leading piece ($X/config.yaml) is judged by the end of the word."""
    glob = text.replace(WILD, "*")
    if not any(c not in "*?[]/" for c in glob) and (not workdir.startswith("/") or "/" in glob.strip("/")):       # $X, $A/$B: nothing is known of it, nothing can be said
        if workdir.startswith("/") and not glob.startswith("/"):                   # (in a known folder a bare * names what lies in it)
            # */* in a known folder: the names below it, part by part (red-team 12-16: cd <home>/.hermes; cat */* passed)
            pcomps = components(_fold(glob), "/" + "/".join(components(workdir)))
            return [h for h in _by_components(pcomps, homes) if h.how != "above"]
        return []
    folded = _fold(glob)
    if len(folded) > 1 and folded.endswith("/"):
        folded = folded.rstrip("/") or "/"                  # pause.jso?/ names what pause.jso? names: the slash only says "a folder"
    hits: list[Hit] = []
    base = "/" + "/".join(components(workdir)) if workdir else ""
    if WILD not in text and (folded.startswith("/") or base):
        hits += _by_components(components(folded, base if not folded.startswith("/") else ""), homes)
    elif WILD in text:
        thin = text.startswith(WILD) and sum(1 for c in folded.split("/") if c and not _all_wild(c)) < 2
        one_name = "/" not in folded and bool(base)             # `*` or `$X` alone, in a known folder: a name in that folder
        first = folded if folded.startswith("/") or (folded.startswith("*") and not one_name) else (base + "/" + folded if base else "*/" + folded)
        # a relative word in a known folder is read there too, where nothing about it is thin (cd <home>/plugin-data; rm -rf *,
        # cd <home>; rm -rf */emporia: red by probe 12-17); a leading unknown may still be an absolute path, read as before
        probes = [(first, thin and not first.startswith(base + "/") if base else thin)]
        if base and not folded.startswith("/") and not first.startswith(base + "/"):
            probes.append((base + "/" + folded, False))
        # each probe also as the kernel walks it (`.`, `..`): ./.h*/k*/* and ~/.h*/. name what .h*/k*/* and ~/.h* name
        probes += [(n, th) for pr, th in probes if (n := _norm_probe(pr)) != pr and n]
        # a shell glob read in a folder nobody can name (cd h*; cd $D) is never ruled out part by part
        known = folded.startswith("/") or (bool(base) and WILD not in base and not any(c in base for c in "*?["))
        for (place, absolute, folder), (probe, thin_probe) in ((pl, pr) for pl in homes.places() for pr in probes):
            path = "/" + "/".join(absolute)
            if thin_probe and place in ("data", "plugin", "scripts"):
                continue                                     # $X/emporia: one known word and a leading unknown names no place
            if slash_free and known and _unrelated(probe, absolute):
                continue                                     # ls ~/*.md: a shell glob that cannot reach this place or above it
            if _fn(path, probe) or (folder and _fn(path + "/x", probe + "/*" if not probe.endswith("*") else probe)):
                hits.append(Hit(place, "glob"))
            elif folder and probe.startswith("/") and "/" in folded.strip("/") and any(c in probe.rsplit("/", 1)[0] for c in "*?[") \
                    and path.count("/") + 1 == probe.rstrip("/").count("/") and _fn(path + "/x", probe.rsplit("/", 1)[0] + "/*"):
                hits.append(Hit(place, "glob"))           # /h/.hermes/*/a.key: the folder the star can be holds a file of that name
            elif folder and probe.startswith("/") and _inside_folder(probe, absolute):
                hits.append(Hit(place, "glob"))           # /h/plugin-data/emporia/pause.jso?: a name inside the folder, part by part
            elif folder and place in ("keys", "secrets") and len(pcomps := [c for c in probe.split("/") if c]) >= 2 and \
                    not _all_wild(pcomps[-2]) and not _is_glob(pcomps[-2]) and _fn(path + "/" + pcomps[-1], probe):
                hits.append(Hit(place, "glob"))           # $X/keys/a: a file in a folder spelled as the keys folder is (ls $X/keys already was)
            for k in range(1, len(absolute)):
                if place in ("keys", "secrets", "config", "jobs", "data") and _fn("/" + "/".join(absolute[:k]), probe.rstrip("/")):
                    hits.append(Hit(place, "above"))
    comps = [c for c in folded.split("/") if c]
    leading_unknown = comps and (comps[0].startswith("*") or folded.startswith("*"))
    # a glob in a known folder was read whole above; a word with an unknown piece anywhere that ends in a name
    # (/$X/auth.json, find's -name auth.json as /<anything>/auth.json) can still be a secret or a key, so its tail is read too
    placed = bool(base) and not folded.startswith("*") and (WILD not in text or (not text.startswith(WILD) and ".." not in folded.split("/")
                                                                                    and not folded.startswith(("/", "~"))))
    if folded.startswith("/") and comps and not any("*" in c or "?" in c or "[" in c for c in comps[:-1]):
        placed = True                                  # /known/folder/*.json: the folder is named, the star only picks inside it (read whole above)
    if slash_free and "/" not in folded and not folded.startswith("~"):
        # a shell glob with no slash (*.json: its stars hold none) is ./*.json, a name in the call's folder (read whole above where that
        # is known), never a name anywhere; an unknown piece ($X.json) may hold a slash and is still read by its tail (guard audit 12-19)
        placed = True
    if placed and ".hermes" in comps and not folded.startswith("/"):
        placed = False                                 # .hermes/*/alpha.key: a relative word shaped like a profile home is read by its tail too (as spelled)
    named_tail = WILD in text and bool(comps) and not _all_wild(comps[-1])     # $X/auth.json yes; ./$X (anything) no
    if (leading_unknown or named_tail or not folded.startswith(("/", "~", "."))) and not placed:
        if comps:
            for place in _place_of_tails(comps):
                hits.append(Hit(place, "hint"))
            last = comps[-1]
            lone = _all_wild(last) and (len(comps) == 1 or (WILD not in comps[-2] and "*" not in comps[-2] and comps[-2] not in (".hermes", "profiles")))
            if _secret_name(last) or (_is_glob(last) and not lone and any(_glob_comp(last, n) for n in SECRET_NAMES)):      # (`src/*`: a star in a named folder)
                hits.append(Hit("secrets", "hint"))
            if last in KEY_BASENAMES or any(last.endswith(s) for s in KEY_SUFFIXES) or any(_has_tail(comps, t) for t in KEY_TAILS):
                hits.append(Hit("keys", "hint"))
            if _has_tail(comps, PLUGIN_TAIL):
                hits.append(Hit("plugin", "hint"))
            if _is_startup(comps):
                hits.append(Hit("startup", "hint"))
    comps_all = [c for c in folded.split("/") if c]
    if folded.startswith("/") and comps_all and _is_glob(comps_all[-1]) and not any(_is_glob(c) or WILD in c for c in comps_all[:-1]):
        for name in (*SECRET_NAMES, *KEY_BASENAMES):        # /r/profiles/bob/.e*: a name it can pick, read as if spelled (another profile's .env)
            if _glob_comp(comps_all[-1], name):
                hits += [Hit(h.place, "glob") for h in _by_components(comps_all[:-1] + [name], homes)]
    if comps_all and _is_glob(comps_all[-1]) and (any(_glob_comp(comps_all[-1], n) for n in STARTUP_NAMES) or _is_startup(comps_all)):
        hits.append(Hit("startup", "glob"))                    # ~/.bash*: a glob that can be a startup file of the shell
    return _unique(hits)


def keys_sample(text: str) -> str:
    """For a find pattern (its unknown pieces cross a slash, as find's * does; a shell glob's do not, so this is find's only): a
    path of a keys folder of any home below where it starts that the pattern picks, another profile's too, or "". find /opt/data
    -path '*keys*' picks /opt/data/x/.hermes/keys/y. Only a pattern that names something after its first unknown piece
    (./<anything> alone stays free: an ordinary walk of a folder)."""
    if WILD not in text:
        return ""
    first = text.index(WILD)
    if not any(c not in "*?[]/" + WILD for c in text[first:]):
        return ""
    glob = _fold(text.replace(WILD, "*"))
    lead = text[:first].rsplit("/", 1)[0] if "/" in text[:first] else ""
    for tail in KEY_TAILS:
        sample = lead + "/x/" + "/".join(p.replace("*", "x") for p in tail) + "/y"
        if _fn(_fold(sample), glob):
            return sample
    return ""


_NAMES_CACHE: dict = {}
_NAMES_CACHE_MAX = 4096


def names(value, homes: dict | None = None, cwd: tuple = (), workdir: str = "") -> list[Hit]:
    """The places a word value can name (see the module text). cwd is the cd chain the resolver saw, workdir the call's own
    folder: a relative word starts at the last absolute one of them. While the call's folder is not certain (`reach.PREFIX`) a
    relative word is read in `reached` too."""
    hits = _cached_names(value, homes, cwd, workdir)
    if reach.PREFIX.get() is not None:
        for word, folder in reached(value, homes, cwd):
            hits += _cached_names(word, homes, (), folder)
        hits = _unique(hits)
    return hits


def reached(value, homes: dict | None = None, cwd: tuple = ()) -> list[tuple]:
    """(word, folder) for each further reading of a word value's relative words while the call's folder is not certain: its
    downward part in the profile home, as a folder nobody knows is read, and in every folder of `guard_reach.folders`. A `cd` to
    an absolute folder in the text names the folder, so there is none; a `cd` nobody can read drops what stood before it."""
    prefix = reach.PREFIX.get()
    if prefix is None:
        return []
    chain = [prefix]
    for c in cwd:
        text = c if isinstance(c, str) else (c.texts[0] if getattr(c, "texts", None) else "")
        if text.startswith(("/", "~")):
            text = _from_own_folder(text)
            if text is None:
                return []
        chain = [*chain, text] if text else []
    free = getattr(value, "slash_free", frozenset())
    h = Homes(homes)
    home = ["/" + "/".join(h.hermes[0])] if h.hermes else []
    out: list[tuple] = []
    for is_pattern, words in ((False, getattr(value, "texts", ()) or ()), (True, getattr(value, "patterns", ()) or ())):
        for word in words:
            rest = _from_own_folder(word) if word.startswith("/") else word       # (a quoted ~ is a name in the folder)
            if not rest:
                continue
            parts = reach.downward(*chain, rest)
            down = "/".join(parts) or "."
            new = sw.Value("unspelled", (), (down,), frozenset((down,) if word in free else ())) if is_pattern \
                else sw.Value("spelled", (down,), ())
            # a shell glob's stars hold no slash; an unknown piece may, and one that starts the word may be an absolute path
            folded = [_fold(p).replace(WILD, "*") if is_pattern and word in free else _fold(p) for p in parts]
            more = [] if folded[:1] and folded[0].startswith(WILD) else reach.folders(folded, _targets(h), _match, WILD)
            out += [(new, folder) for folder in dict.fromkeys(home + more)]
    return out


def _from_own_folder(text: str) -> str | None:
    """The rest of an absolute word that goes through a process's folder link (`/proc/self/cwd/x`), which starts in the call's
    folder; None for any other."""
    link = process_folder(text)
    return link[0] if link else None


def _targets(h: Homes) -> list[tuple[list[str], bool]]:
    """Everything a relative word can be on the way to: every place row under every home, the folder this code runs from, the
    shell's startup files and folders, the other key folders of the user's home and a process's environment."""
    key = (h.home, tuple(map(tuple, h.roots)), tuple(h.keys_dirs), id(ROWS))
    got = _TARGETS.get(key)
    if got is None:
        user = components(h.home)
        got = [(absolute, folder) for _, absolute, folder in h.places()]
        got += [(OWN_FOLDER, True), (["proc", "self", "environ"], False)]
        got += [((user if t[0].startswith(".") else []) + list(t), t in STARTUP_FOLDERS) for t in (*STARTUP_TAILS, *STARTUP_FOLDERS)]
        got += [(user + list(t), True) for t in KEY_TAILS]
        if len(_TARGETS) >= 16:
            _TARGETS.clear()
        _TARGETS[key] = got
    return got


_TARGETS: dict = {}


def _cached_names(value, homes: dict | None, cwd: tuple, workdir: str) -> list[Hit]:
    """`_names`, once for a word that stands many times in one text (an option repeated thirty thousand times): the answer depends
    on the word, the homes, the folders and the rows, which a call holds fixed."""
    try:
        key = (tuple(sorted((homes or {}).items())), tuple(c if isinstance(c, str) else tuple(getattr(c, "texts", ()) or ()) for c in cwd), workdir,
               getattr(value, "texts", ()), getattr(value, "patterns", ()), getattr(value, "slash_free", frozenset()), id(ROWS))
        hash(key)
    except (TypeError, AttributeError):
        return _names(value, homes, cwd, workdir)
    got = _NAMES_CACHE.get(key)
    if got is None:
        if len(_NAMES_CACHE) >= _NAMES_CACHE_MAX:
            _NAMES_CACHE.clear()
        got = _NAMES_CACHE[key] = _names(value, homes, cwd, workdir)
    return list(got)


def _names(value, homes: dict | None = None, cwd: tuple = (), workdir: str = "") -> list[Hit]:
    h = Homes(homes)
    bases = [workdir]                                         # the folders the word may be read in
    for c in cwd:
        text = c if isinstance(c, str) else (c.texts[0] if getattr(c, "texts", None) else "")
        found, only = link_readings(text) if text else ([], False)
        if only and found[0][0] == "folder":
            text = found[0][1]                                # cd into a process's folder link: from the folder the call is in
        elif found:
            text = ""                                         # cd through an open descriptor: a folder only the shell knows
        if not text:
            # a folder the call cannot name (cd -, popd, cd $X): it may be the one it was in, none, or the Hermes home
            bases = list(dict.fromkeys(bases + [""] + ["/" + "/".join(h.hermes[0])] * bool(h.hermes)))
        elif text.startswith("/"):
            bases = [text]
        else:
            bases = list(dict.fromkeys(b.rstrip("/") + "/" + text if b else "" for b in bases))
    for b in [b for b in bases if b.startswith("/") and b != workdir][:4]:       # a folder entered through a link is the folder it leads to
        try:
            real = os.path.realpath(b)
        except (OSError, ValueError):
            continue
        if real != b:
            bases.append(real)
    free = getattr(value, "slash_free", frozenset())
    texts: list[str] = []
    patterns: list[tuple[str, bool]] = []
    linked: list[tuple[str, bool, bool, bool]] = []            # words through a link: (rest, a pattern, slash free, the caller's own folder)
    hits: list[Hit] = []

    def place(word: str, is_pattern: bool, slash_free: bool, depth: int = 0) -> None:
        """Sort one word: read as spelled, read from a folder a link stands for, or not read at all."""
        found, only = link_readings(word) if word else ([], False)
        if not only:
            (patterns if is_pattern else texts).append((word, slash_free) if is_pattern else word)
        for kind, rest, own in found:
            unspelled = is_pattern and (WILD in rest or any(c in rest for c in GLOB))
            if kind == "root":
                if depth >= MAX_LINK_DEPTH:
                    hits.append(Hit(UNREAD, "names"))
                else:
                    place(rest[1:], unspelled, slash_free, depth + 1)
            elif kind == "open" and ".." in rest.split("/"):
                hits.append(Hit(UNREAD, "names"))             # `..` from an open descriptor: beside a folder nobody spelled
            elif kind == "folder" or rest != ".":
                linked.append((rest, unspelled, slash_free, own and kind == "folder"))

    for text in getattr(value, "texts", ()) or ():
        place(text, False, False)
    for pat in getattr(value, "patterns", ()) or ():
        place(pat, True, pat in free)
    for base in bases:
        for text in texts:
            hits += _text_hits(text, h, base)
        for pat, slash_free in patterns:
            hits += _pattern_hits(pat, h, base, slash_free)
    home = (homes or {}).get("HERMES_HOME") or ""
    for rest, is_pattern, slash_free, own in linked:
        # the caller's own folder is the call's; another process's (a number, $$, a variable), an open descriptor's, or a call
        # whose folder is not known, may be the Hermes home as well
        there = bases if own and any(b.startswith("/") for b in bases) or not home.startswith("/") else list(dict.fromkeys([*bases, home]))
        for base in there:
            hits += _pattern_hits(rest, h, base, slash_free) if is_pattern else _text_hits(rest, h, base)
    return _unique(hits)


def _text_hits(text: str, h: Homes, base: str) -> list[Hit]:
    """What one spelled word names in one folder: as it is written (`..` taken back by name) and where it leads on this disk."""
    if not text:
        return []
    comps = components(text, base if base.startswith("/") else "")
    hits = _concrete(comps, h, base)
    real = _physical(text, base, comps)
    if real is not None:
        hits += _concrete(real, h, base)                        # a link (or a folder of one) is read where it leads too
    if not base and text in _data_names():                      # a runtime file's own name, in a folder the call cannot name
        hits.append(Hit("data", "hint"))
    if len(text) < 1024 and ":" in text.strip(":") or "," in text and "=" in text:          # -v SRC:DST, --mount source=SRC,target=DST
        for piece in text.replace(",", ":").replace("=", ":").split(":"):
            if piece.startswith(("/", "~")) and piece != text:
                hits += _concrete(components(piece, ""), h, base)
    return hits


def _pattern_hits(pat: str, h: Homes, base: str, slash_free: bool) -> list[Hit]:
    """What one unspelled or glob word can name in one folder: as written, and with its spelled leading folders where they lead."""
    hits = _pattern(pat, h, base, slash_free)
    if not any(c in pat for c in "/") and ("*" in pat or WILD in pat or "?" in pat or "[" in pat):
        hits += _bare_glob(pat, h, base)
    parts = pat.split("/")
    n = next((i for i, p in enumerate(parts) if _is_glob(p)), len(parts))
    if ".." in parts[n + 1:]:
        # a glob or an unknown piece, then `..`: the piece may be a link, and `..` then starts where that link leads, which
        # no reading of the word can say (q*/../name with q a link into another folder)
        hits.append(Hit(UNREAD, "names"))
    lead = "/".join(parts[:n])
    if n < len(parts) and lead.strip("/."):                     # s/../E*: the folders before the first unknown piece, as the kernel walks them
        real = _physical(lead, base, components(lead, base if base.startswith("/") else ""))
        if real is not None:
            hits += _pattern("/" + "/".join([*real, *parts[n:]]), h, base, slash_free)
    return hits


@functools.lru_cache(maxsize=64)
def _real(path: str) -> str:
    """Where an absolute home really is ("" when it is not absolute or the lookup fails)."""
    if not path.startswith("/"):
        return ""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return ""


#: The longest path the kernel takes in one call: a longer word opens nothing, so it is not looked up.
MAX_PATH = 4096


def _physical(text: str, base: str, lexical: list[str] | None = None) -> list[str] | None:
    """The folded parts of where a path leads on this disk, read as it is written: each link followed where it stands, a `..`
    taken from where the link led (`link/../name` is beside the link's target, not beside the link). The lexical reading
    (components) pops `..` by name, so the two differ exactly when a link is on the way; the caller judges both and keeps
    every finding. One lookup, linear in the parts; a missing end is kept as written below the last folder that exists. None
    when it leads where the lexical reading says, when the word is not absolute and has no known folder, is longer than the
    kernel takes, or the lookup fails."""
    if not text.startswith("/"):
        if not base.startswith("/"):
            return None
        text = base.rstrip("/") + "/" + text
    if len(text) > MAX_PATH:
        return None
    try:
        real = os.path.realpath(text)
    except (OSError, ValueError):
        return None
    if lexical is not None and [_fold(c) for c in real.split("/") if c] == lexical:
        return None                                             # no link on the way (nearly every word): nothing more to read
    parts = components(real)
    return None if parts == lexical else parts


def _data_names() -> frozenset:
    """The names of the files the runtime keeps in plugin-data/emporia/ (guard_facts.FILES: folders and patterns left out)."""
    return frozenset(f["name"] for f in getattr(facts, "FILES", ()) if f.get("folder") == "plugin-data" and not f["name"].endswith("/")
                     and "<" not in f["name"])


def _bare_glob(pat: str, homes: Homes, base: str) -> list[Hit]:
    """A glob with no slash (.e*, auth.*, *.priv) in the working folder: the places a file of that name in a Hermes home is."""
    folded = _fold(pat.replace(WILD, "*"))
    hits: list[Hit] = []
    comps = components("x", base) if base.startswith("/") else None
    inside = comps is not None and (_in_hermes_home(comps, homes) or _place_of_tails(comps[:-1] + ["keys"]) == ["keys"])
    if not inside:
        return hits
    for name in SECRET_NAMES:
        if _fn(name, folded):
            hits.append(Hit("secrets", "glob"))
    for name in ("keys",):
        if _fn(name, folded):
            hits.append(Hit("keys", "glob"))
    return hits


def key_env_names() -> tuple:
    """The environment names that hold a key or unlock a vault of one (a name in a call is a finding: EMPORIA_*_PRIVATE_KEY)."""
    return ("EMPORIA_IDENTITY_PRIVATE_KEY", "EMPORIA_ENCRYPTION_PRIVATE_KEY", "EMPORIA_X402_EVM_PRIVATE_KEY",
            "EMPORIA_X402_SOLANA_PRIVATE_KEY", "EMPORIA_OPERATOR_PRIVATE_KEY", "EMPORIA_X402_PHRASE_SECRET",
            "EMPORIA_ENCRYPTION_RETIRED_KEYS", *facts.VAULT_SECRETS, "EMPORIA_SIGNER_TOKEN", "MM_CLI_TOKEN", "MM_MNEMONIC", "MM_PASSWORD",
            "EMPORIA_SIGNER_DIR", "EMPORIA_LINKED_IDENTITY_KEY", "EMPORIA_LINKED_ENCRYPTION_KEY", "EMPORIA_LINKED_EVM_KEY",
            "EMPORIA_LINKED_SOLANA_KEY", "EMPORIA_LINKED_PHRASE_SECRET")


def _key_env_starts(text: str, up: str):
    """Where each key environment name starts in `up`, `text` in upper case (whole: no longer name goes on from it). What comes
    before it is the caller's to judge. A name known by its beginning alone is looked for as it is written: a program's own
    `op_session_id` is none."""
    def ends(at: int) -> bool:
        return at >= len(up) or not (up[at].isalnum() or up[at] == "_")
    for name in key_env_names():
        at = up.find(name)
        while at >= 0:
            if ends(at + len(name)):
                yield at
            at = up.find(name, at + 1)
    for prefix in facts.VAULT_SECRET_PREFIXES:          # the rest of the name is the person's account
        at = text.find(prefix)
        while at >= 0:
            end = at + len(prefix)
            while not ends(end):
                end += 1
            if end > at + len(prefix):
                yield at
            at = text.find(prefix, at + 1)


def names_key_env(text: str) -> bool:
    """Whether a word or a string value holds one of the key environment names (as a name: not inside a longer one)."""
    if "_" not in text and len(text) < 8:
        return False
    up = text.upper()
    return any(not at or not (up[at - 1].isalnum() or up[at - 1] == "_") for at in _key_env_starts(text, up))


def expands_key_env(text: str) -> bool:
    """Whether a statement expands one of the key environment names (`$NAME`, `${NAME}`, `${env:NAME}`, `${!NAME}`): the value is printed
    or handed on, as the name spelled in a command's words is."""
    if "$" not in text:
        return False
    up = text.upper()
    for at in _key_env_starts(text, up):
        j = at
        if up[max(0, j - 4):j] == "ENV:":
            j -= 4
        while j and up[j - 1] in "{!":
            j -= 1
        if j and up[j - 1] == "$":
            return True
    return False


def proc_environ(comps: list[str]) -> bool:
    """/proc/<pid>/environ: every process's environment."""
    return len(comps) >= 3 and comps[0] == "proc" and comps[-1] == "environ"


def environ_word(text: str, workdir: str = "") -> bool:
    """Whether a word names a process's environment, absolute or by enough parent steps from the call's folder (up to the
    root, then the process folder), as written or where it leads."""
    if "environ" not in text.casefold():
        return False
    base = workdir if workdir.startswith("/") else ""
    if proc_environ(components(text, base)):
        return True
    prefix = reach.PREFIX.get()
    if prefix is not None and not text.startswith(("/", "~")):           # a folder not certain: it may be a process's own
        down = "/".join(reach.downward(prefix, text))
        if any(proc_environ(components(down, folder)) for folder in (PROC + "/self", PROC, "/")):
            return True
    real = _physical(text, base) if WILD not in text else None
    return real is not None and proc_environ(real)
