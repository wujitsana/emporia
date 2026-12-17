"""`emporia update` for an install that is not a git checkout and not the Hermes plugin's: managed, pip, uv tool, SDK dependency.

The same mechanism as `hermes emporia update` (`emporia.runtime_swap`: stage beside, verify, import check, switch the `runtime`
link, check again, roll back on a failure, keep exactly one previous), only the source of "which commit" differs: the person's
`--to <full sha>`, else `releases.json` on the project's main branch, read here and only here, when the person runs this command.
Nothing is scheduled and nothing runs by itself (catalog rule 3).

An install that is not managed is never guessed at: the command prints the one exact line for its package manager, and
`--adopt` moves to the managed layout (a new `~/.local/share/emporia/`; the old install is left as it is).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from emporia import compat, managed, release_source, runtime_swap as rs
from emporia.cli_hints import localize



def run_cmd(argv: list[str], cwd: Path | None = None) -> str:
    """One command of an update; its failure is a SwapFailed carrying the tail of what it said."""
    try:
        out = subprocess.run([str(a) for a in argv], cwd=cwd, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise rs.SwapFailed(f"`{' '.join(map(str, argv[:3]))}` did not run: {exc}") from exc
    if out.returncode != 0:
        raise rs.SwapFailed(f"`{' '.join(map(str, argv[:4]))}` failed:\n{(out.stderr or out.stdout).strip()[-800:]}")
    return out.stdout


def _python_of(folder: Path) -> str:
    return str(Path(folder) / ".venv" / "bin" / "python")


def check_runtime(folder: Path, run: Callable[..., str] = run_cmd) -> None:
    """The folder's own Python imports it, lists the MCP tools and has the guard block what it must (`emporia.update_check`)."""
    try:
        out = run([_python_of(folder), "-I", "-m", "emporia.update_check"])
    except rs.SwapFailed as exc:
        if "No module named emporia.update_check" not in str(exc):
            raise
        run([_python_of(folder), "-I", "-c", "import emporia, emporia.cli, emporia.mcp_server"])
        return
    try:
        answer = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        answer = {}
    if not answer.get("ok"):
        raise rs.SwapFailed(f"its own check did not pass ({answer.get('error') or 'the guard or the MCP server did not answer'})")


def _oldest_wiring(folder: Path, run: Callable[..., str]) -> int:
    try:
        return int(run([_python_of(folder), "-I", "-c", "from emporia.guard import check; print(check.OLDEST_WIRING)"]).strip())
    except (rs.SwapFailed, ValueError):
        return 0


def _key_dirs() -> list[Path]:
    from emporia import agent_init
    base = agent_init.default_dir("x").parent
    return [p for p in sorted(base.glob("*")) if (p / "host-wiring.json").is_file()] if base.is_dir() else []


def _line(entry: dict) -> str:
    return f"{entry.get('version', '?')} ({str(entry.get('sha', ''))[:12]})"


def relation(mine_version: str, target_version: str) -> str:
    """"newer", "same" or "older": the target release against the one that runs ("unknown" for a commit named by hand)."""
    a, b = compat._key(mine_version), compat._key(target_version)
    if not b or not a:
        return "unknown"
    return "newer" if b > a else "older" if b < a else "same"


def cmd(args: argparse.Namespace, *, fetch: Callable[[str], str] = release_source.fetch_text, run: Callable[..., str] = run_cmd,
        say: Callable[[str], object] = print, tty: bool | None = None, root: Path | None = None) -> int:
    kind = managed.kind()
    adopt = bool(getattr(args, "adopt", False))
    root = root or managed.managed_root() or (managed.default_root() if adopt else None)
    repo = getattr(args, "repo", "") or release_source.REPO_URL
    tty = sys.stdin.isatty() if tty is None else tty
    if getattr(args, "rollback", False):
        if root is None or rs.kind(root) != "linked":
            say("update: this install has no earlier runtime kept (only a managed install keeps one).")
            return 1
        try:
            with rs.lock(root):
                went = rs.rollback(root, "you asked for it", say)
        except rs.SwapFailed as exc:
            say(f"update: {exc}")
            return 1
        say("update: went back to the previous runtime. Restart the host (Claude Code: a new session, or /mcp)." if went else
            "update: there is no usable earlier runtime to go back to.")
        if went:
            say("update: if this machine's relay database was already upgraded by the newer runtime, the older runtime "
                "refuses to start on it (the database is newer than it knows). Restore the backup the upgrade made "
                "first: `emporia relay db restore <the emporia.pre-upgrade-... file in the backup folder>`, then restart "
                "the relay.")
        return 0 if went else 1
    # which commit
    to = (getattr(args, "to", "") or "").strip().lower()
    try:
        if to:
            if not release_source.SHA.fullmatch(to):
                say("update: --to takes a full 40-character commit, never a branch, tag or short sha.")
                return 2
            if not getattr(args, "any_branch", False) and not release_source.on_main(to, fetch):
                say(f"update: commit {to[:12]} is not confirmed on the project's main branch (a fork's commit, or GitHub's rate "
                    "limit); release commits are on main. Add --any-branch only if you mean another branch.")
                return 1
            target = {"version": "?", "sha": to, "tree": "", "oldest_supported": ""}
        else:
            target = release_source.latest(fetch)
    except release_source.NoRelease as exc:
        say(f"update: {exc}. Nothing was changed. Name a commit yourself: `emporia update --to <full sha>`.")
        return 1
    live = rs.current_folder(root) if root else None
    from emporia import __version__
    mine = {"version": __version__, "sha": rs.head_of(live) if live else ""}
    rel = relation(mine["version"], target["version"])
    if getattr(args, "check", False):
        differs = mine["version"] != target["version"] or (mine["sha"] and mine["sha"] != target["sha"])
        if rel == "older":
            note = (" That is OLDER than the one you run; `emporia update` refuses it "
                    "(name a commit with `--to <full sha>` to go back on purpose).")
        elif rel == "newer":
            note = " That is newer than the one you run."
        else:
            note = " The same version as the one you run." if differs else " Nothing newer."
        say(f"update: you run {_line(mine)}; the latest release is {_line(target)}." + note)
        return 0
    if rel == "older" and not to:
        say(f"update: the latest release ({_line(target)}) is older than the {_line(mine)} you run, so nothing was changed. "
            "To go back on purpose, name the commit yourself: `emporia update --to <full sha>`.")
        return 1
    if root is None:
        say(f"update: this Emporia is a {kind} install, which {localize('emporia')} does not move by itself. Run:\n  "
            + managed.install_command(kind, target["sha"], repo)
            + "\nor move to the managed layout (one command, then every update is `emporia update`):\n  emporia update --adopt")
        return 0
    if live is not None and mine["sha"] == target["sha"]:
        say(f"update: already at {_line(mine)}; nothing to do.")
        return 0
    uv = shutil.which("uv")
    base_python = shutil.which("python3") or sys.executable
    sha, tree = target["sha"], target["tree"]
    try:
        with rs.lock(root):
            folder = rs.stage(root, sha, build=lambda d: (rs.fetch_checkout(d, repo, sha, run), rs.build_packages(d, sha, run, uv, base_python)),
                              verify=lambda d: rs.verify_checkout(d, sha, tree, run), check=lambda d: check_runtime(d, run), say=say, tree=tree)
            newest = _oldest_wiring(folder, run)
            stale = [r for r in managed.read_wiring_records(_key_dirs()) if int(r.get("wiring", 0) or 0) < newest]
            if stale and not (getattr(args, "yes", False) or tty):
                say(f"update: {len(stale)} host wiring(s) would be too old for the new runtime and would block every call. The new "
                    "runtime is built and kept; nothing was switched. Run `emporia update --yes` from a terminal to switch and "
                    "then write the wiring again (`emporia agent guard-config HOST KEY_DIR`).")
                return 1
            rs.swap(root, sha, tree, say)
            result = rs.settle(root, health=lambda: _health(root, run), repairs=lambda: _repairs(root, run), say=say)
            if result.get("result") != "updated":                 # put back, or (no earlier runtime) left in place having failed
                say("update: " + (rs.notice(rs.read_state(root)) or "the new runtime did not pass its check"))
                rs.ack(root)
                return 1
            rs.prune(root, say=say)
    except rs.SwapFailed as exc:
        rs.note_result(root, "failed", to=target["version"], stays=mine["version"], why=str(exc).splitlines()[0][:200])
        say(f"update: the new runtime could not be built beside the one that runs, which is unchanged: {exc}")
        say("       " + (rs.notice(rs.read_state(root)) or ""))
        return 1
    say(rs.notice(rs.read_state(root)))
    rs.ack(root)
    if stale:
        say("Your host's hook lines are older than this runtime accepts: `emporia agent guard-config HOST KEY_DIR`, merge, restart the host.")
    if adopt:
        say(f"Managed install at {root}. Point a host at it: `{root}/runtime/.venv/bin/emporia agent connect HOST --apply`, then "
            "`emporia agent guard-config HOST KEY_DIR`. The old install was left as it was.")
    say("Restart the host so it starts the new runtime (Claude Code: a new session, or /mcp).")
    return 0


def _health(root: Path, run: Callable[..., str]) -> tuple[bool, str]:
    try:
        check_runtime(Path(root) / rs.LINK, run)
    except rs.SwapFailed as exc:
        return False, str(exc).splitlines()[0][:200]
    return True, ""


def _repairs(root: Path, run: Callable[..., str]) -> dict:
    try:
        return json.loads(run([_python_of(Path(root) / rs.LINK), "-m", "emporia.cli", "agent", "repairs", "run", "--json"]).strip().splitlines()[-1])
    except (rs.SwapFailed, ValueError, IndexError):
        return {"ran": [], "pending": []}
