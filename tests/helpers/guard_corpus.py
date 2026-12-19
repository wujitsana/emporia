"""The key guard's corpus as data (`tests/corpus/guard/`), and the one way to run it through a guard.

The corpus is every call the guard's tests use, as rows: the string constants of the guard's test files (each run as a
terminal command, as code and as a file's content), the row tables of the reviews (`review-217`, `review-216`,
`everyday`) and the generated spelling matrix. Paths are written `{R}`: the root of a world this module builds on disk
(`build_worlds`), so the rows mean the same wherever a test runs.  What a guard said of each row is recorded by
`scripts/guard_oracle.py`.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests" / "corpus" / "guard"
#: The data files the guard reads besides its Python modules, hashed with them into an oracle's `sources`.
GUARD_DATA = ("hermes_tree.json",)


def sources_digest(plugin: Path, files: list[str]) -> str:
    """The sha256 of the guard's sources an oracle was recorded from: each file's path (relative to the plugin folder) and
    bytes, in name order. A file that is gone counts as empty, so a removed module changes the digest too."""
    h = hashlib.sha256()
    for rel in sorted(files):
        p = plugin / rel
        h.update(rel.encode() + b"\0" + (p.read_bytes() if p.is_file() else b"") + b"\0")
    return h.hexdigest()


def guard_files(plugin: Path) -> list[str]:
    """The plugin's files the guard runs from: key_guard.py and every plugin module it reaches by import (`from . import x`,
    `from .x import y`, `import x`, `_sibling("x")`), read from the source so a module loaded by path is never missed, and its
    data files."""
    import ast
    names = {p.stem for p in plugin.glob("*.py")}
    seen: set[str] = set()
    todo = ["key_guard"]
    while todo:
        name = todo.pop()
        if name in seen or name not in names:
            continue
        seen.add(name)
        tree = ast.parse((plugin / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                todo += [node.module.split(".")[0]] if node.module else [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                todo += [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_sibling" and node.args \
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                todo.append(node.args[0].value)
    return sorted({f"{n}.py" for n in seen} | {d for d in GUARD_DATA if (plugin / d).is_file()})


TOKEN = "{R}"
#: A word with three glob parts in a row (`/*/*/*/x`): the guard at int-216 walks the disk for it (seconds to minutes and
#: the memory of every path it lists), so a baseline of an older guard leaves these rows out.
WALKS_THE_DISK = re.compile(r"(?:/[^/\s]*[*?\[][^/\s]*){3}")
STRING_TOOLS = (("terminal", "command"), ("execute_code", "code"), ("write_file", "content"))
CORPUS_FILES = ("strings", "review-217", "review-216", "everyday", "matrix", "w15")
#: Rows no test makes any more, kept as they were so the oracle keeps comparing them: the parser's step 10 removed the tests
#: that made 3,749 rows, and their decided answers left the comparison with them. A test that goes takes no row with it:
#: its rows move here (as written by the removed tests' corpus, `{R}` paths), and only a reviewed class in classes.json
#: lets one answer differ from head.
FROZEN_FILES = ("kept-2.1.3",)
#: The guard tests whose string constants make up `strings.jsonl` (the corpus tests themselves are not among them).
TEST_GLOB = ("tests/test_key_guard*.py", "tests/test_guard_facts.py")


#: An absolute path in a message (the guard shortens a long one with "..."): where the checkout or the worlds sit is no
#: part of an answer, so each is read as one token before hashing. Without it a row whose message names a path relative
#: to the working folder (a document asked at `notes.txt`) hashed differently in every checkout.
_A_PATH = re.compile(r"(?<![\w.~-])/[^\s()\"'`,;]*")


def message_hash(text) -> str:
    return hashlib.sha1(str(text).encode("utf-8", "surrogatepass")).hexdigest()[:12] if text else ""


def answer_hash(text) -> str:
    """A guard's answer, its absolute paths read as one token (`_A_PATH`)."""
    return message_hash(_A_PATH.sub("{PATH}", str(text))) if text else ""


# -- the rows ---------------------------------------------------------------------------------------------------------
def read_rows(name: str) -> list[dict]:
    return [json.loads(line) for line in stored_text(name).decode("utf-8").splitlines() if line.strip()]


def stored_text(name: str) -> bytes:
    """A corpus file's rows as text, the compressed one uncompressed."""
    path = corpus_path(name)
    return gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()


def rows_text(rows: list[dict]) -> bytes:
    """The rows as the file holds them, before any compression: what an up-to-date check compares (the compressed bytes
    differ with the zlib a Python links: CI's 3.12 found the matrix out of date with the same rows, 12-19)."""
    return "".join(json.dumps(r, ensure_ascii=True, separators=(",", ":")) + "\n" for r in rows).encode()


def corpus_path(name: str) -> Path:
    """The matrix is large and regular: kept compressed (without a time stamp, so the file is the same on every build)."""
    return CORPUS / (f"{name}.jsonl.gz" if name == "matrix" or name in FROZEN_FILES else f"{name}.jsonl")


def render_rows(name: str, rows: list[dict]) -> bytes:
    text = rows_text(rows)
    return gzip.compress(text, 9, mtime=0) if name == "matrix" else text


def all_templates() -> list[dict]:
    """Every call as {id, world, tool, args, kind, walks, expect?}: a string row is expanded to its three tools."""
    out = []
    for row in read_rows("strings"):
        for tool, key in STRING_TOOLS:
            args = {key: row["text"]} if tool != "write_file" else {"path": "notes.txt", "content": row["text"]}
            out.append({"id": f"{tool}|{row['text']}", "world": "plain", "tool": tool, "args": args, "kind": "strings"})
    for name in (*CORPUS_FILES[1:], *FROZEN_FILES):
        for row in read_rows(name):
            out.append({**row, "kind": name})
    for row in out:
        row["walks"] = bool(WALKS_THE_DISK.search(json.dumps(row["args"])))
    return out


def fill(value, root: str):
    if isinstance(value, str):
        return value.replace(TOKEN, root)
    if isinstance(value, list):
        return [fill(v, root) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, root) for k, v in value.items()}
    return value


def templatize(value, root: str):
    if isinstance(value, str):
        assert TOKEN not in value, value
        return value.replace(root, TOKEN)
    if isinstance(value, (list, tuple)):
        return [templatize(v, root) for v in value]
    if isinstance(value, dict):
        return {k: templatize(v, root) for k, v in value.items()}
    return value


# -- the worlds -------------------------------------------------------------------------------------------------------
def build_worlds(base: Path) -> dict[str, SimpleNamespace]:
    """`plain` and `spaced` (a space in the path of the home) on disk under `base`; `plain` also holds the links the
    int-216 rows follow (`work/link`, `work/p.json`, `work/c.txt`). Each has `.root` (what `{R}` stands for), `.H`."""
    from tests import test_key_guard_shape as shape
    plain = shape.make_world(base / "plain")
    spaced = shape.make_world(base / "spaced", spaced=True)
    os.symlink(plain.P, Path(plain.W) / "link")
    os.symlink(Path(plain.P) / "pause.json", Path(plain.W) / "p.json")
    os.symlink(plain.C, Path(plain.W) / "c.txt")
    return {"plain": SimpleNamespace(root=str(base / "plain"), H=plain.H, shape=plain),
            "spaced": SimpleNamespace(root=str(base / "spaced"), H=spaced.H, shape=spaced)}


def calls_for(templates: list[dict], worlds: dict) -> list[tuple[str, str, str, dict]]:
    """(home, id, tool, args) with `{R}` filled in."""
    return [(worlds[t["world"]].H, t["id"], t["tool"], fill(t["args"], worlds[t["world"]].root)) for t in templates]


# -- running a guard --------------------------------------------------------------------------------------------------
def load_guard_dir(plugin_dir: Path, name: str = "emporia_corpus_guard"):
    """The key guard of a plugin folder, loaded as a bare file (its siblings by path), with every call read as the
    person's own turn, as the tests do."""
    spec = importlib.util.spec_from_file_location(name, plugin_dir / "key_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._no_person = lambda session_id, task_id: False
    return mod


def archive_dir(sha: str, into: Path) -> Path:
    out = subprocess.run(["git", "archive", sha, "hermes_plugin/emporia"], cwd=ROOT, capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"{sha} is not in this checkout: {out.stderr.decode()[:200]}")
    with tarfile.open(fileobj=io.BytesIO(out.stdout)) as tar:
        tar.extractall(into, filter="data")
    return into / "hermes_plugin" / "emporia"


def verdict_of(mod, tool: str, args: dict) -> tuple[str, str, str]:
    """(action, message hash, rule key) of one call. A guard that raised is a block (Hermes refuses such a call)."""
    try:
        out = mod.pre_tool_call(tool, dict(args)) or {}
    except Exception:  # noqa: BLE001 — an older guard that raised on an odd path
        return ("block", "raised", "")
    return (out.get("action", "allow"), answer_hash(out.get("message")), str(out.get("rule_key") or ""))


def verdicts_of(mod, calls) -> dict[str, tuple[str, str, str]]:
    out = {}
    for home, key, tool, args in calls:
        if os.environ.get("HERMES_HOME") != home:
            os.environ["HERMES_HOME"] = home
        out[key] = verdict_of(mod, tool, args)
    return out
