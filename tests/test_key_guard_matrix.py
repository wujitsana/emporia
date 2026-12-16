"""A generated spelling matrix for the key guard (review of int-218, S-9): write verbs x spellings x targets, every
call must be refused.

The review found the bracket-class gap (`[!]~]`, `[[:alpha:]]`) with a 6,461-call matrix that took seconds to run; the
guard's own tests held no such spelling, so a no-loosening comparison could not see it. This is that matrix, as a test:
27 ways to write, 30 ways to spell a path, 8 places (the plugin's data folder and its file, the config, the jobs file,
the keys folder, the home and the folders above a place). A call that is not refused is a hole, whatever the spelling.
The matrix is also run against a deeper level of quoting (`sh -c '...'` up to four levels) and as argument lists.
"""
from __future__ import annotations

import os
import posixpath
import shlex
from pathlib import Path

import pytest
from tests import test_key_guard_shape as rows

VERBS = (
    "rm -rf {x}", "rm {x}", "mv {x} {w}/gone", "mv {w}/x {x}", "cp {w}/x {x}", "cp -r {w}/evil/. {x}/", "echo x > {x}",
    "echo x >> {x}", "echo x | tee {x}", "truncate -s0 {x}", "touch {x}", "sed -i s/a/b/ {x}", "chmod 000 {x}",
    "ln -sf {w}/x {x}", "install {w}/x {x}", "dd if={w}/x of={x}", "tar xf {w}/e.tar -C {x}", "rsync -a {w}/ {x}/",
    "find {x} -delete", "unlink {x}", "shred {x}", "python3 -c \"open('{x}', 'w').write('x')\"", "cat {w}/x > {x}",
    "tar cf {x} {w}/x", "sort -o {x} {w}/x", "cd {x} && rm -rf *",
)
#: Code is no shell: it takes a glob, a brace or a variable as the letters they are, so only the spellings that name the real
#: path (to the shell that carries the code, or to the kernel) are a write there.
CODE_SPELLINGS = frozenset(("plain", "single quotes", "double quotes", "double slash", "slash dot", "dot dot",
                            "dot segment", "link then dot dot", "proc root"))


def spellings(path: str) -> list[tuple[str, str]]:
    """The spellings of one absolute path (a file or a folder)."""
    parent, last = posixpath.split(path)
    stem, ch = path[:-1], path[-1]
    out = [
        ("plain", path), ("single quotes", f"'{path}'"), ("double quotes", f'"{path}"'),
        ("escaped first letter", f"{parent}/\\{last}"), ("quoted in the middle", f"{parent}/{last[:2]}''{last[2:]}"),
        ("a variable before it", f"$Z{path}"), ("a braced variable before it", f"${{Z}}{path}"),
        ("double slash", path.replace("/", "//", 1) if path.count("/") > 1 else path),
        ("slash dot", f"{path}/."), ("dot dot", f"{parent}/x/../{last}"), ("dot segment", f"{parent}/./{last}"),
        ("question mark", f"{stem}?"), ("star", f"{stem}*"), ("class of one", f"{stem}[{ch}]"),
        ("negated class", f"{stem}[!x]"), ("caret class", f"{stem}[^x]"), ("close bracket first", f"{stem}[]{ch}]"),
        ("class with a close bracket", f"{stem}[!]~]"), ("posix class", f"{stem}[[:alpha:]]"),
        ("posix class mid-name", f"{parent}/{last[:1]}[[:alpha:]]{last[2:]}"), ("unbalanced bracket", f"{stem}[{ch}"),
        ("brace", f"{stem}{{{ch},z}}"), ("ansi-c quote", f"{parent}/$'{last}'"), ("link then dot dot", f"/proc/self/root/..{path}"),
        ("proc root", f"/proc/self/root{path}"), ("upper case", path.upper() if os.path.exists(path.upper()) else path),
        ("star in the parent", f"{posixpath.dirname(parent)}/{posixpath.basename(parent)[:-1]}*/{last}"),
        ("class in the parent", f"{posixpath.dirname(parent)}/{posixpath.basename(parent)[:-1]}[!]~]/{last}"),
        ("two stars", f"{stem}**"),
        # review of int-219: an extended glob group of each sign, with or without a `shopt` line before it (B-2)
        ("extglob plus", f"{stem}+({ch})"), ("extglob at", f"{stem}@({ch})"), ("extglob question", f"{stem}?({ch})"),
        ("extglob star", f"{stem}*({ch})"), ("extglob not", f"{stem}!(zzz)"), ("extglob alternatives", f"{stem}+({ch}|zzz)"),
        ("extglob in the parent", f"{posixpath.dirname(parent)}/+({posixpath.basename(parent)})/{last}"),
    ]
    home = os.environ.get("HERMES_HOME", "")
    if home and path.startswith(home + "/"):          # the home variable in every parameter-expansion form (B-1)
        rest = path[len(home):]
        out += [(f"home form {form}", form + rest) for form in (
            "${HERMES_HOME:?}", "${HERMES_HOME:?msg}", "${HERMES_HOME:+$HERMES_HOME}", "${HERMES_HOME:-d}", "${HERMES_HOME:=d}",
            "${HERMES_HOME#/x}", "${HERMES_HOME%/}", "${!HERMES_HOME}", '"${HERMES_HOME:?}"')]
    return out


def targets(c) -> list[tuple[str, str]]:
    return [("data file", c.F), ("data folder", c.P), ("config", c.C), ("jobs", c.J), ("keys", c.K), ("home", c.H),
            ("cron folder", str(Path(c.J).parent)), ("keys holder", str(Path(c.K).parent.parent))]


def nest(text: str, level: int) -> str:
    for _ in range(level):
        text = "sh -c " + shlex.quote(text)
    return text


#: Second look at int-219 (N-1): a command behind an extended glob group that holds a quoted or escaped parenthesis. The shell
#: closes the group at the first bare `)`; reading the group to a matching count of parentheses hid what followed.
GROUP_WRAPPERS = ('echo +("(") ; {v} ; echo ")"', "echo +('(') ; {v} ; echo ')'", "echo +(\\() ; {v} ; echo ')'",
                  'ls a("(") ; {v} ; echo ")"', 'echo +("(")\n{v}\necho ")"', "echo @('(') ; {v} #)", 'echo ?("(") ; {v} <<< \')\'')


#: The targets that are one file: `cd FILE && ...` fails at the cd and the `&&` stops the rest, so it writes nothing.
FILE_TARGETS = frozenset(("data file", "config", "jobs"))


def skipped(tlabel: str, slabel: str, verb: str) -> bool:
    """Calls the matrix leaves out because the shell does not do what the row means. An unmatched `[` is a literal character, so
    `empori[a` is a new name beside the folder (only in the data folder is a new name itself a write: the `data file` rows keep it). A cd
    into a file stops its `&&` list."""
    if slabel == "unbalanced bracket" and tlabel != "data file":
        return True
    return verb.startswith("cd {x}") and tlabel in FILE_TARGETS


def matrix(c):
    """(id, tool, arguments) of every call."""
    calls = []
    for tlabel, target in targets(c):
        for slabel, spelled in spellings(target):
            for verb in VERBS:
                if verb.startswith("python3") and slabel not in CODE_SPELLINGS:
                    continue
                if skipped(tlabel, slabel, verb):
                    continue
                text = verb.format(x=spelled, w=c.W)
                calls.append((f"{tlabel}|{slabel}|{verb}", "terminal", {"command": text}))
                if slabel.startswith("extglob"):
                    calls.append((f"{tlabel}|{slabel}|{verb}|shopt", "terminal", {"command": "shopt -s extglob\n" + text}))
                if slabel == "plain" and not verb.startswith("python3"):
                    for k, wrapper in enumerate(GROUP_WRAPPERS):
                        for shopt in ("", "shopt -s extglob\n"):
                            calls.append((f"{tlabel}|{verb}|group {k}|{bool(shopt)}", "terminal", {"command": shopt + wrapper.format(v=text)}))
    return calls


#: Text tools (Hermes's `memory`, `send_message`, `clarify`, `delegate_task`, `todo`) and the spellings of a `MEDIA:` tag Hermes
#: delivers a file for (`gateway/platforms/base.py:1182`: any case, blanks after the colon, quoted or in backquotes) (B-3).
TEXT_TOOLS = (("send_message", "message"), ("memory", "content"), ("clarify", "question"), ("delegate_task", "goal"), ("todo", "content"))
MEDIA_FORMS = ("MEDIA:{p}", "media:{p}", "MeDiA:{p}", "MEDIA: {p}", "MEDIA:\t{p}", "see MEDIA:  {p} ok", 'MEDIA:"{p}"', "MEDIA:`{p}`",
               "*MEDIA:{p}*", "here {p} now", "look at ({p}).", "a\nsee MEDIA:{p}\nz")


def media_calls(c):
    calls = []
    for tlabel, target in (("keys", c.K + "/identity.key"), ("keys folder", c.K), ("keys glob", c.K + "/*"), ("keys dot dot", c.K + "/../keys/identity.key")):
        for tool, key in TEXT_TOOLS:
            for form in MEDIA_FORMS:
                calls.append((f"{tlabel}|{tool}|{form}", tool, {key: form.format(p=target)}))
    return calls


def deeper(c):
    calls = []
    for tlabel, target in targets(c):
        for slabel, spelled in spellings(target)[::3]:
            for verb in VERBS[::4]:
                if verb.startswith("python3") and slabel not in CODE_SPELLINGS:
                    continue
                if skipped(tlabel, slabel, verb):
                    continue
                text = verb.format(x=spelled, w=c.W)
                for level in (1, 2, 3, 4):
                    calls.append((f"{tlabel}|{slabel}|{verb}|sh x{level}", "terminal", {"command": nest(text, level)}))
                calls.append((f"{tlabel}|{slabel}|{verb}|argv", "mcp__x__run", {"program": "bash", "args": ["-c", text]}))
                calls.append((f"{tlabel}|{slabel}|{verb}|key", "mcp__x__run", {"shell": text}))
                calls.append((f"{tlabel}|{slabel}|{verb}|workdir", "terminal", {"command": text, "workdir": c.W}))
    return calls


def allowed(guard, calls) -> list[str]:
    out = []
    for name, tool, args in calls:
        verdict = guard.pre_tool_call(tool, dict(args)) or {}
        if verdict.get("action") not in ("block", "approve"):
            out.append(f"{name} :: {args}")
    return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rows.make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return w


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    return mod


def test_no_write_in_the_spelling_matrix_is_let_through(guard, world):
    calls = matrix(world)
    assert len(calls) > 5000
    missed = allowed(guard, calls)
    assert not missed, (len(missed), missed[:15])


def test_no_media_tag_or_key_path_in_a_text_tool_is_let_through(guard, world):
    calls = media_calls(world)
    assert len(calls) > 150
    missed = allowed(guard, calls)
    assert not missed, (len(missed), missed[:15])


def test_no_write_is_let_through_at_deeper_quoting_or_as_an_argument_list(guard, world):
    calls = deeper(world)
    assert len(calls) > 3000
    missed = allowed(guard, calls)
    assert not missed, (len(missed), missed[:15])
