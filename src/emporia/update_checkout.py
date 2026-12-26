"""`emporia update` in a git checkout: the checkout's own branch, pulled when a person runs the command.

Not in a runtime the catalog plugin installed: setup takes this file out of it (catalog rule 3, `runtime_swap.UPDATERS`)."""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path


def pull(repo: Path, run: Callable[[list[str], Path], bool]) -> bool:
    """Fast-forward `repo` to its branch; False, with the reason said, when nothing was changed."""
    git = shutil.which("git")
    if not git or not (repo / ".git").exists():
        print(f"update: {repo} is not a git checkout — update it the way it was installed, "
              f"then run `emporia update --no-pull`")
        return False
    dirty = subprocess.run([git, "status", "--porcelain", "--untracked-files=no"], cwd=repo,
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        print("update: this checkout has changes of its own; commit or stash them first:\n" + dirty)
        return False
    before = subprocess.run([git, "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    if not run([git, "pull", "--ff-only"], repo):
        print("update: the pull did not go through (see above); nothing else was changed")
        return False
    after = subprocess.run([git, "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    print("  already up to date with its branch" if before == after
          else f"  was at {before[:12]}: `git checkout {before[:12]}` goes back")
    return True
