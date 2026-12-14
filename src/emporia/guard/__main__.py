"""`python -m emporia.guard check|turn ...`: the hook entry without the rest of the command line (`emporia.cli` loads every command's
parser first; a hook runs at every tool call and a prompt, so it starts only what it needs). Same arguments as `emporia guard`."""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    if given[:1] == ["check"]:
        from emporia.guard import check
        return check.main(given[1:])
    if given[:1] == ["turn"]:
        from emporia.guard import turn
        return turn.main(given[1:])
    print("usage: python -m emporia.guard check|turn ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
