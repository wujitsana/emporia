"""Versioned runtime folders and the one way to move between them.

One copy in git, in the plugin's folder; the wheel carries it too (`pyproject.toml` force-includes it, as the guard's
rule files), so the Hermes plugin and the runtime's own `emporia update` run the same code. Standard library only, and it
starts no program itself: every command (git, uv, the new Python) arrives through the callables a caller passes in, so a
test can stand in for each and so the one place that starts programs is the caller's, where it is read and reviewed with the
rest of the plugin's child processes (the scan still reads this file like any other).

Layout, under `<root>` (`plugin-data/emporia/` on Hermes, `~/.local/share/emporia/` for a managed install elsewhere):

    <root>/runtime-<sha12>/     one folder per version: code and its own .venv, never edited after it is verified
    <root>/runtime              a link to one of them: the only thing an update changes (one atomic rename)
    <root>/update-state.json    current, previous, staged, and the last result (words and numbers, no key)
    <root>/update.lock          one updater at a time

Nothing here fetches anything by itself: `stage` calls the `build` a person's command handed it. Catalog rule 3.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path

LINK = "runtime"
PREFIX = "runtime-"
STATE = "update-state.json"
REPAIRS = "repairs.json"
LOCK = "update.lock"
_NEW_LINK = ".runtime-new"
KEEP = 2                                  # the current runtime and one previous: exactly one (decision D4)


class SwapFailed(Exception):
    """A step of an update did not pass; what changed has been put back, and the words say what to do."""


# ── Where things are ─────────────────────────────────────────────────────────

def folder_for(root: Path, sha: str) -> Path:
    return Path(root) / f"{PREFIX}{sha[:12]}"


def head_of(folder: Path) -> str:
    """The commit a clone is at, from its .git/HEAD (no program is started). "" when it cannot be read."""
    git = Path(folder) / ".git"
    try:
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head
        ref = head.split(None, 1)[1]
        try:
            return (git / ref).read_text().strip()
        except OSError:
            for line in (git / "packed-refs").read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split()[0]
    except (OSError, IndexError):
        pass
    return ""


def version_of(folder: Path) -> str:
    """The release a runtime folder holds (its package's __version__), "" when unreadable."""
    try:
        m = re.search(r'__version__\s*=\s*"([^"]+)"', (Path(folder) / "src" / "emporia" / "__init__.py").read_text())
        return m.group(1) if m else ""
    except OSError:
        return ""


def kind(root: Path) -> str:
    """`none` (no runtime), `legacy` (a real folder: 2.1.2 and before), `linked`, `dangling` (a link to nothing)."""
    link = Path(root) / LINK
    if link.is_symlink():
        return "linked" if link.exists() else "dangling"
    if link.is_dir():
        return "legacy"
    return "none" if not link.exists() else "dangling"


def current_folder(root: Path) -> Path | None:
    """The folder the runtime link points at (or the legacy folder itself); None when there is none."""
    k = kind(root)
    link = Path(root) / LINK
    if k == "linked":
        return Path(os.path.realpath(link))
    return link if k == "legacy" else None


def folder_of(python: str | Path) -> str:
    """The folder of the runtime an interpreter path (`<runtime>/.venv/bin/python`) is in now, the `runtime` link
    followed; "" while there is no interpreter there (between two names, or half built)."""
    path = Path(python)
    try:
        return os.path.realpath(path.parent.parent.parent) if os.path.isfile(path) else ""
    except OSError:
        return ""


async def until_moved(python: str | Path, started: str, every_s: float) -> str:
    """Returns the new folder once `python` is in another one than `started` at two looks in a row, so a link that is
    missing for a moment, or moved and put back, moves nothing."""
    seen = ""
    while True:
        await asyncio.sleep(every_s)
        now = folder_of(python)
        if now and now == seen and now != started:
            return now
        seen = now


# ── The state file ───────────────────────────────────────────────────────────

def read_state(root: Path) -> dict:
    try:
        data = json.loads((Path(root) / STATE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _folder(path: Path) -> None:
    """Make a folder and its parents. In the Hermes plugin that is `_common.make_folder` (it will not bring back the home of a deleted
    profile, nor write the root profile); the runtime's own copy, which has no such neighbor, makes it plainly."""
    try:
        from ._common import make_folder
    except ImportError:
        os.makedirs(path, exist_ok=True)
    else:
        make_folder(path)


def _write_json(path: Path, data: dict) -> None:
    _folder(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_state(root: Path, state: dict) -> None:
    _write_json(Path(root) / STATE, state)


def _entry(folder: Path, sha: str = "", tree: str = "") -> dict:
    return {"sha": sha or head_of(folder), "tree": tree, "version": version_of(folder), "folder": Path(folder).name,
            "verified_at": int(time.time())}


def note_result(root: Path, result: str, **fields) -> dict:
    """Set `last` (what the notice and doctor read): result is updated, unchanged, failed or rolled_back."""
    state = read_state(root)
    state["last"] = {"result": result, "at": int(time.time()), **fields}
    write_state(root, state)
    return state


@contextlib.contextmanager
def lock(root: Path):
    """One updater at a time (an advisory lock on `update.lock`). Where the platform has none, no lock is held."""
    _folder(Path(root))
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(Path(root) / LOCK, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SwapFailed("another update of Emporia is running; wait for it to finish, then try again") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ── Stage ────────────────────────────────────────────────────────────────────

def stage(root: Path, sha: str, build: Callable[[Path], object], verify: Callable[[Path], object],
          check: Callable[[Path], object], say: Callable[[str], object] = print, tree: str = "") -> Path:
    """Build `runtime-<sha12>` beside the live one: `build(folder)` fetches the one commit and installs its packages,
    `verify(folder)` holds it to the pinned commit, tree and file bytes, `check(folder)` imports it with its own Python.
    Nothing that runs is touched. A failure deletes the folder (unless it is the live one) and raises SwapFailed."""
    root = Path(root)
    folder = folder_for(root, sha)
    live = current_folder(root)
    if live is not None and Path(os.path.realpath(live)) == Path(os.path.realpath(folder)):
        # that is the runtime already: but only when the folder the link names holds this commit (a folder named for
        # a sha is a claim, not a proof); a mismatch stops here, before anything is built or swapped
        at = head_of(folder)
        if at != sha:
            raise SwapFailed(f"the live runtime folder {folder.name} is named for {sha[:12]} but holds "
                             f"{at[:12] if at else 'a commit that cannot be read'}. Nothing was changed; "
                             "`hermes emporia doctor` has the detail, and a fresh install of the pinned release "
                             "puts it right.")
        return folder
    kept = folder.is_dir() and head_of(folder) == sha
    state = read_state(root)
    state["staged"] = {"sha": sha, "tree": tree, "folder": folder.name, "started_at": int(time.time())}
    write_state(root, state)
    try:
        if kept:                                                  # the previous runtime, or a stage that finished: prove it again
            try:
                verify(folder)
                check(folder)
                return folder
            except Exception:                                     # noqa: BLE001 — a folder that no longer passes is built again
                say(f"  the kept folder {folder.name} no longer passes its check: building it again")
                shutil.rmtree(folder, ignore_errors=True)
        elif folder.exists():
            shutil.rmtree(folder, ignore_errors=True)             # the leftover of a stage that stopped half way
        build(folder)
        verify(folder)
        check(folder)
        return folder
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise SwapFailed(str(exc)) from exc
    finally:
        state = read_state(root)
        state.pop("staged", None)
        write_state(root, state)


# ── The legacy folder (2.1.2 and before) ─────────────────────────────────────

def _text_files(venv: Path) -> Iterable[Path]:
    """The files of a venv that hold its own absolute path: its config, its scripts, the editable-install pointers
    and the install records. Links are never followed (`bin/python` is one)."""
    yield venv / "pyvenv.cfg"
    bin_dir = venv / "bin"
    if bin_dir.is_dir():
        for p in bin_dir.iterdir():
            yield p
    for site in (venv / "lib").glob("python*/site-packages") if (venv / "lib").is_dir() else ():
        for p in site.iterdir():
            if p.suffix == ".pth" or p.name.startswith("__editable__"):
                yield p
            elif p.suffix == ".dist-info" and (p / "direct_url.json").exists():
                yield p / "direct_url.json"


def rewrite_paths(venv: Path, old: str, new: str) -> list[str]:
    """Replace the folder a venv was made in with the one it now sits in, in every file that names it (an editable
    install's pointer: moving the folder alone leaves it aimed at the old path, which would soon hold other code).
    Returns the files changed."""
    changed: list[str] = []
    for path in _text_files(Path(venv)):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
                continue
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if old not in text:
            continue
        mode = path.stat().st_mode
        path.write_bytes(text.replace(old, new).encode("utf-8"))
        os.chmod(path, mode & 0o7777)
        changed.append(str(path.relative_to(venv)))
    return changed


def proof_code(folder: Path) -> str:
    """The Python that proves a runtime folder imports its own code: prints the real path of the emporia package."""
    return "import os, emporia; print(os.path.realpath(emporia.__file__))"


def proves(folder: Path, printed: str) -> bool:
    """Whether the path `proof_code` printed lies inside `folder` (its code, not another version's)."""
    try:
        Path(printed.strip().splitlines()[-1]).resolve().relative_to(Path(folder).resolve())
        return True
    except (ValueError, IndexError, OSError):
        return False


def migrate_legacy(root: Path, prove: Callable[[Path], str], say: Callable[[str], object] = print) -> bool:
    """Make the single real `runtime` folder one of the versions: rename it to `runtime-<its commit>`, aim its venv's
    editable pointer at that name, and prove with `prove(folder)` (runs the folder's own Python on `proof_code`, returns what it
    printed) that it imports its own code. Returns whether it is usable as the previous runtime. The risk the
    design names: a moved venv whose pointer still held the old path would import the NEW code after the swap."""
    root = Path(root)
    link = root / LINK
    if kind(root) != "legacy":
        raise SwapFailed("there is no single runtime folder to move into the versioned layout")
    sha = head_of(link)
    folder = folder_for(root, sha) if sha else root / f"{PREFIX}legacy"
    if folder.exists():
        raise SwapFailed(f"{folder.name} is already there; move or remove it, then run the update again")
    old_names = {str(link), os.path.join(os.path.realpath(root), LINK)}
    # A directory cannot be replaced by a link in one step (rename(2) refuses a directory over a link, and a link over a
    # directory), so `runtime` is missing between these two calls: the rename, then the link (made beside it and
    # renamed over `runtime`), and nothing slow runs in between. The old paths in the venv resolve through the link.
    os.rename(link, folder)
    try:
        _point(root, folder)
    except OSError as exc:                                        # no link could be made: the folder goes back where it runs from
        os.rename(folder, link)
        raise SwapFailed(f"the runtime could not be moved into the versioned layout ({exc}); it is back as it was") from exc
    for name in sorted(old_names):
        rewrite_paths(folder / ".venv", name, str(folder))
    try:
        usable = bool(sha) and proves(folder, prove(folder))
    except Exception:                                             # noqa: BLE001 — a proof that cannot run is a proof that failed
        usable = False
    state = read_state(root)
    state["legacy"] = {"folder": folder.name, "sha": sha, "usable_for_rollback": usable, "migrated_at": int(time.time())}
    state["current"] = {**_entry(folder, sha), **({} if usable else {"unusable": True})}
    write_state(root, state)
    say(f"  moved the existing runtime to {folder.name} ({'usable' if usable else 'NOT usable'} as the previous runtime)")
    return usable


# ── Swap, settle, roll back ──────────────────────────────────────────────────

def _point(root: Path, folder: Path) -> None:
    """Aim the `runtime` link at `folder`: a new link beside it, renamed over (one atomic step)."""
    tmp = Path(root) / _NEW_LINK
    with contextlib.suppress(OSError):
        tmp.unlink()
    os.symlink(folder.name, tmp)                                  # relative: the whole root can move
    os.replace(tmp, Path(root) / LINK)


def swap(root: Path, sha: str, tree: str = "", say: Callable[[str], object] = print) -> None:
    """Point `runtime` at the verified `runtime-<sha12>`; record what it was as `previous`. A legacy folder must have
    been moved by `migrate_legacy` first."""
    root = Path(root)
    folder = folder_for(root, sha)
    if not folder.is_dir():
        raise SwapFailed(f"{folder.name} is not there to switch to")
    if kind(root) == "legacy":
        raise SwapFailed("the old single runtime folder is still in place")
    state = read_state(root)
    live = current_folder(root)
    was = dict(state.get("current") or {})
    if live is not None and live.is_dir() and (not was or was.get("folder") != live.name):
        was = _entry(live)                                        # a runtime the state file has not seen
    if was.get("folder") and was["folder"] != folder.name and (root / was["folder"]).is_dir():
        state["previous"] = was                                   # carries `unusable` from the legacy move
    elif not was or was.get("folder") == folder.name:
        state.setdefault("previous", None)
    state["current"] = _entry(folder, sha, tree)
    write_state(root, state)
    _point(root, folder)
    say(f"  runtime now {folder.name}")


def rollback(root: Path, why: str, say: Callable[[str], object] = print, busy: Callable[[Path], bool] | None = None) -> bool:
    """Point `runtime` back at `previous`. Returns False (and changes nothing) when there is no usable previous. The folder
    left behind is deleted unless a process still runs from it (`busy`, by default `in_use`, as `prune` asks): a rollback
    days after an update finds the gateway's servers and bridges running from it, and the next prune removes it."""
    root = Path(root)
    state = read_state(root)
    prev = state.get("previous") or {}
    folder = Path(root) / str(prev.get("folder", ""))
    if not prev or prev.get("unusable") or not folder.is_dir() or not prev.get("folder"):
        note_result(root, "failed", why=why, rolled_back=False)
        return False
    failed = state.get("current") or {}
    _point(root, folder)
    state["current"] = {**prev, "verified_at": int(time.time())}
    state["previous"] = None
    state["last"] = {"result": "rolled_back", "at": int(time.time()), "from": failed.get("version", ""),
                     "to": prev.get("version", ""), "why": why, "failed_sha": failed.get("sha", "")}
    write_state(root, state)
    if failed.get("folder") and failed["folder"] != prev["folder"]:
        left = Path(root) / failed["folder"]
        if (busy or in_use)(left):
            say(f"  kept {left.name}: a process still runs from it (removed by a later update, once nothing does)")
        else:
            shutil.rmtree(left, ignore_errors=True)
    say(f"  went back to {folder.name}: {why}")
    return True


def settle(root: Path, health: Callable[[], tuple[bool, str]], repairs: Callable[[], dict] | None = None,
           say: Callable[[str], object] = print) -> dict:
    """After a swap: the new runtime must pass `health()` (ok, detail); otherwise roll back. Then run the repairs
    (`repairs()` returns {"ran": [...], "pending": [...]}); a repair that fails never rolls back the runtime. Records
    `last` and returns it. Where the check fails and there is no usable previous runtime to go back to, the runtime that
    failed stays in place and `last` says exactly that (`failed`, `in_place`): never the words of a failed follow, whose
    runtime is untouched. Only `updated` is a success."""
    root = Path(root)
    state = read_state(root)
    prior = state.get("previous") or {}
    now = state.get("current") or {}
    try:
        ok, detail = health()
    except Exception as exc:                                      # noqa: BLE001
        ok, detail = False, str(exc)
    if not ok:
        why = detail or "its check did not pass"
        if rollback(root, why, say):
            return read_state(root)["last"]
        return note_result(root, "failed", to=now.get("version", ""), why=why, rolled_back=False, in_place=True)["last"]
    done = {}
    if repairs is not None:
        try:
            done = repairs() or {}
        except Exception as exc:                                  # noqa: BLE001
            done = {"ran": [], "pending": [], "error": str(exc)[:200]}
    state = read_state(root)
    state["last"] = {"result": "updated", "at": int(time.time()), "from": prior.get("version", ""),
                     "to": now.get("version", ""), "to_sha": now.get("sha", ""), "repairs": len(done.get("ran", [])),
                     "pending": list(done.get("pending", [])), "acked": False}
    write_state(root, state)
    return state["last"]


# ── Prune ────────────────────────────────────────────────────────────────────

def in_use(folder: Path) -> bool:
    """Whether a running process has files of this folder mapped (Linux: /proc/<pid>/maps). Where that cannot be
    read, False; a process this user cannot see is not counted."""
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    needle = str(Path(folder).resolve()).encode()
    for pid in proc.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            if needle in (pid / "maps").read_bytes():
                return True
        except OSError:
            continue
    return False


def prune(root: Path, busy: Callable[[Path], bool] = in_use, say: Callable[[str], object] = print) -> list[str]:
    """Keep the current and the previous runtime; delete other `runtime-*` folders unless a process still runs from
    one. Returns the names removed."""
    root = Path(root)
    state = read_state(root)
    keep = {(state.get(k) or {}).get("folder") for k in ("current", "previous", "staged")}
    live = current_folder(root)
    if live:
        keep.add(live.name)
    gone = []
    for p in sorted(root.glob(f"{PREFIX}*")):
        if p.name in keep or not p.is_dir() or p.is_symlink():
            continue
        if busy(p):
            say(f"  kept {p.name}: a process still runs from it")
            continue
        shutil.rmtree(p, ignore_errors=True)
        gone.append(p.name)
    return gone


# ── What a person reads ──────────────────────────────────────────────────────

#: Why a rollback ran when the person typed it (any other reason is a check that failed).
ASKED = "you asked for it"


def notice(state: dict, command: str = "hermes emporia update") -> str:
    """The one update line (fixed words from `update-state.json`), "" when there is nothing to say or it was read."""
    last = state.get("last") or {}
    if not last or last.get("acked"):
        return ""
    result, to, frm = last.get("result"), last.get("to") or "the new release", last.get("from") or ""
    came = f" (from {frm})" if frm else ""
    if result == "updated":
        n, pending = int(last.get("repairs", 0)), last.get("pending") or []
        ran = f", {n} repair{'s' if n != 1 else ''} ran" if n else ""
        if pending:
            return (f"Emporia updated to {to}{came}: runtime verified against the plugin's pin{ran}. "
                    f"One step left, yours: {'; '.join(pending)}")
        return f"Emporia updated to {to}{came}: runtime verified against the plugin's pin{ran}."
    if result == "rolled_back" and last.get("why") == ASKED:
        return f"Emporia went back to {to}{came}, as you asked."
    if result == "rolled_back":
        return (f"Emporia went back to {to}: {frm or 'the new release'} did not pass its check ({last.get('why', 'it failed')}). "
                f"Nothing to do; `{command.replace('update', 'doctor')}` has the detail.")
    if result == "failed" and last.get("in_place"):
        return (f"Emporia's runtime is now {to} and it did not pass its check ({last.get('why', 'it failed')}); there was no usable "
                f"earlier runtime to go back to, so it stays in place and may not work. Run `{command}` again; "
                f"`{command.replace('update', 'doctor')}` has the detail.")
    if result == "failed":
        return (f"Emporia's plugin is at {to if last.get('to') else 'a newer release'}; the runtime could not follow "
                f"({last.get('why', 'the update did not complete')}) and still runs {last.get('stays') or 'its current release'}. "
                f"Nothing is broken. Try: `{command}`.")
    return ""


def ack(root: Path) -> None:
    """Mark the last result as read: the notice is shown once (status and doctor call this after printing it)."""
    state = read_state(root)
    if state.get("last") and not state["last"].get("acked"):
        state["last"]["acked"] = True
        write_state(root, state)


# ── Building a version folder (commands arrive through `run(argv, cwd=None) -> stdout`, raising on failure) ──────────

LOCKED_REQUIREMENTS = Path("installer") / "runtime-requirements.txt"
_IMPORT_ROOTS = ("src", "installer")
#: The code that moves an install to another commit by itself, for installs outside the catalog. Catalog rule 3: it is stripped
#: from a runtime the plugin installs (`strip_updaters`), and `verify_checkout(absent=...)` lets these be missing, never changed.
UPDATERS = ("src/emporia/release_source.py", "src/emporia/update_checkout.py", "src/emporia/update_managed.py")


def strip_updaters(folder: Path) -> None:
    """Take the updaters out of a runtime the catalog plugin installed. One that cannot be removed stays (`emporia update`
    refuses in such a runtime before it reaches them) and is still held to the pin's bytes."""
    for name in UPDATERS:
        with contextlib.suppress(OSError):
            (Path(folder) / name).unlink()


def fetch_checkout(folder: Path, repo: str, sha: str, run: Callable[..., str]) -> None:
    """The one commit `sha` of `repo` in a new folder: not a clone (no history), asked for by its full sha."""
    folder = Path(folder)
    _folder(folder)
    run(["git", "init", "--quiet", str(folder)])
    run(["git", "-C", str(folder), "remote", "add", "origin", repo])
    run(["git", "-C", str(folder), "fetch", "--quiet", "--depth=1", repo, sha])
    run(["git", "-C", str(folder), "checkout", "--quiet", "--force", "--detach", sha])


def _not_as_pinned(folder: Path, sha: str, run: Callable[..., str]) -> list[str]:
    """The commit's files whose bytes here are not that commit's, read from the files themselves: the index can be told to
    look away (`update-index --assume-unchanged` or `--skip-worktree`), and then `git status` and `checkout --force` both
    pass a changed file by."""
    git = ["git", "-C", str(folder)]
    wanted: dict[str, str] = {}
    out: list[str] = []
    for entry in filter(None, run([*git, "ls-tree", "-r", "-z", sha]).split("\0")):
        meta, _, path = entry.partition("\t")
        mode, kind, obj = meta.split()
        if kind != "blob":
            continue
        here = folder / path
        if mode == "120000":                     # a symlink: its target is its content
            if not here.is_symlink() or os.readlink(here) != run([*git, "cat-file", "blob", obj]):
                out.append(path)
        elif here.is_symlink() or not here.is_file():
            out.append(path)
        else:
            wanted[path] = obj
    paths = list(wanted)
    for i in range(0, len(paths), 200):
        chunk = paths[i:i + 200]
        got = run([*git, "hash-object", "--", *chunk]).split()
        out += [p for p, h in zip(chunk, got, strict=True) if h != wanted[p]]
    return out


def verify_checkout(folder: Path, sha: str, tree: str, run: Callable[..., str], absent: tuple[str, ...] = ()) -> None:
    """Catalog rule 3: the folder is exactly the reviewed code. Its HEAD is the pinned commit (a full sha names one commit;
    no branch, tag or ref is followed), that commit's tree is `tree` when one is named, no tracked file differs from it (by
    the files' own bytes, not only what the index says), and no code beside it would be imported (an editable install puts
    `src` on sys.path; the CLI loads `installer/` by path; a cache in `__pycache__` is not code). A file named in `absent` may be missing; there, it is held to its bytes like every
    other. Raises SwapFailed."""
    folder = Path(folder)
    gone = {p for p in absent if not os.path.lexists(folder / p)}

    def git(*args: str) -> str:
        try:
            return run(["git", "-C", str(folder), *args]).strip()
        except Exception:  # noqa: BLE001 — the injected run raises its own error types; an unreadable repository answers like a wrong one
            return ""
    head = git("rev-parse", "HEAD")
    if head != sha:
        raise SwapFailed(f"the runtime at {folder} is at {head[:12] or '?'}, not the pinned {sha[:12]}")
    if git("cat-file", "-t", sha) != "commit":
        raise SwapFailed(f"the pinned {sha[:12]} is not a commit in {folder}")
    if tree and git("rev-parse", f"{sha}^{{tree}}") != tree:
        raise SwapFailed(f"the runtime's tree at {sha[:12]} is not the one the pin records ({tree[:12]}): refusing to run it")
    status = [s for s in git("status", "--porcelain", "--untracked-files=no").splitlines() if s.strip() not in {f"D {p}" for p in gone}]
    changed = "\n".join(status) or "\n".join(p for p in _not_as_pinned(folder, sha, run) if p not in gone)
    if changed:
        raise SwapFailed(f"the runtime at {folder} has files that differ from the pinned commit:\n{changed[:500]}")
    listed = run(["git", "-C", str(folder), "ls-files", "--others", "-z", "--", *_IMPORT_ROOTS])
    extra = "\n".join(p for p in listed.split("\0")
                      if p.endswith((".py", ".pth", ".so", ".pyd")) or (p.endswith(".pyc") and "__pycache__/" not in p))
    if extra:
        raise SwapFailed(f"the runtime at {folder} has code the pinned commit does not hold (remove the files listed, "
                         f"then run `hermes emporia update` again):\n{extra[:500]}")


def build_packages(folder: Path, sha: str, run: Callable[..., str], uv: str | None, python: str) -> None:
    """The agent's packages into `folder/.venv`: from the lock with `uv`, else `pip` with every file's hash."""
    folder = Path(folder)
    if uv:
        run([uv, "sync", "--quiet", "--frozen", "--no-dev", "--extra", "x402"], cwd=folder)
    else:
        locked = folder / LOCKED_REQUIREMENTS
        if not locked.is_file():
            raise SwapFailed(f"this Emporia ({sha[:12]}) has no hash-locked requirements ({LOCKED_REQUIREMENTS}); install uv "
                             "(https://docs.astral.sh/uv/) and run the update again")
        run([python, "-m", "venv", "--clear", str(folder / ".venv")])
        pip = [str(folder / ".venv" / "bin" / "python"), "-m", "pip", "install", "--quiet"]
        run([*pip, "--require-hashes", "--no-deps", "-r", str(locked)])
        run([*pip, "--no-deps", "-e", str(folder)])
    marker = folder / ".venv" / "emporia-installed"
    _folder(marker.parent)
    marker.write_text(sha + "\n")
