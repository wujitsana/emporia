"""Stand-ins for the update tests: a local git repo that plays the project's repository, runtime folders with a real
(pip-less) venv whose editable-install pointer names the folder as `uv` writes it, and the legacy `runtime` folder of 2.1.2.
Nothing here touches the network; packages are never installed (a venv made without pip, one `.pth` file)."""
from __future__ import annotations

import json
import os
import subprocess
import venv
from pathlib import Path

_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.test",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(*args: str, cwd: Path) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **_ENV}, capture_output=True, text=True, check=True)
    return out.stdout.strip()


CHECK = '''import json, sys
import emporia
ok = {ok}
print(json.dumps({{"ok": ok, "version": emporia.__version__, "tools": 3, "guard_blocks": ok}}))
sys.exit(0 if ok else 1)
'''
REPAIRS = '''import json, sys
print(json.dumps({{"ran": {ran}, "pending": {pending}}}))
'''


def source_files(version: str, *, check_ok: bool = True, ran=("old-skills",), pending=()) -> dict[str, str]:
    """The files of a fake release: the package, its CLI and the two modules an update runs in the new runtime."""
    return {
        "pyproject.toml": f'[project]\nname = "emporia"\nversion = "{version}"\n',
        "src/emporia/__init__.py": f'__version__ = "{version}"\n',
        "src/emporia/cli/__init__.py": "",
        "src/emporia/cli/__main__.py": REPAIRS.format(ran=list(ran), pending=list(pending)),
        "src/emporia/update_check.py": CHECK.format(ok=check_ok),
        "src/emporia/lazy.py": f'WHERE = "{version}"\n',
    }


def make_source(tmp: Path, releases: dict[str, dict] | None = None) -> tuple[str, dict[str, dict]]:
    """A repo with one commit per release, served as a file:// URL. Returns (url, {version: {"sha", "tree"}})."""
    releases = releases or {"2.1.1": {}, "2.1.2": {}, "2.1.3": {}}
    work = tmp / "source-work"
    work.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=work)
    found: dict[str, dict] = {}
    for version, opts in releases.items():
        for rel in [p for p in work.rglob("*") if p.is_file() and ".git" not in p.parts]:
            rel.unlink()
        for rel, text in source_files(version, **opts).items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        git("add", "-A", cwd=work)
        git("commit", "-q", "-m", f"release {version}", cwd=work)
        found[version] = {"sha": git("rev-parse", "HEAD", cwd=work), "tree": git("rev-parse", "HEAD^{tree}", cwd=work)}
    bare = tmp / "source.git"
    git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp)
    return f"file://{bare}", found


def fake_venv(folder: Path) -> None:
    """`folder/.venv` as `uv sync` leaves it: a venv (no pip) with the project installed editable by one pointer file
    holding the folder's own absolute `src` path."""
    venv.EnvBuilder(with_pip=False, symlinks=True).create(folder / ".venv")
    site = next((folder / ".venv" / "lib").glob("python*/site-packages"))
    (site / "_emporia.pth").write_text(f"{folder}/src\n")
    dist = site / "emporia-0.dist-info"
    dist.mkdir(exist_ok=True)
    (dist / "direct_url.json").write_text(json.dumps({"url": f"file://{folder}", "dir_info": {"editable": True}}))
    script = folder / ".venv" / "bin" / "emporia"
    script.write_text(f"#!{folder}/.venv/bin/python\nprint('emporia')\n")
    script.chmod(0o755)


def python_of(folder: Path) -> Path:
    return Path(folder) / ".venv" / "bin" / "python"


def imported_from(folder: Path) -> Path:
    """Where the folder's own Python finds the emporia package (resolved)."""
    out = subprocess.run([str(python_of(folder)), "-I", "-c", "import os, emporia; print(os.path.realpath(emporia.__file__))"],
                         capture_output=True, text=True, check=True)
    return Path(out.stdout.strip())


def legacy_runtime(root: Path, url: str, sha: str) -> Path:
    """2.1.2's layout: `root/runtime` a real checkout of `sha` with its own venv (editable pointer at that path)."""
    rt = root / "runtime"
    rt.mkdir(parents=True)
    git("init", "-q", cwd=rt)
    git("fetch", "-q", "--depth=1", url, sha, cwd=rt)
    git("checkout", "-q", "--detach", sha, cwd=rt)
    fake_venv(rt)
    (rt / ".venv" / "emporia-installed").write_text(sha + "\n")
    return rt


def fake_install_packages(rt: Path, sha: str, uv, first: bool) -> None:
    """What `setup_cli._install_packages` is replaced by in a test: the pip-less venv with its editable pointer."""
    fake_venv(Path(rt))

