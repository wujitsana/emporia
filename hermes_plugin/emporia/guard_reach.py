"""The folders a relative word must also be read in when the call's folder is not certain.

A word with its leading `..` taken off is its downward part d (`../../keys/a` is `keys/a`). Read from a folder F with k
steps up, it is read as A/d, where A is F less k parts. It can be a protected place P, lie under one or be a folder that
holds one only when A is on the way to P (A = the first i parts of P) and d goes on the same way (`d[j]` matches `P[i+j]`).
From any other A the path leaves the way to every protected place. So those A, per word, are the whole set: nothing has to
be known about F, and most words (`README.md`, `src`) have none.

Two folders have every name on the way: a folder protected as a whole (keys, the plugin's data and code) and a folder
whose next step is any name (`profiles/`).

Not covered, because they hang on F itself: a link that lies in F, the text of a file run from F, and a protected place of
a Hermes home the guard does not know. A word that starts with an unknown piece (`$X/a`) may be absolute: no folder says more about
it than the profile home does, which the caller always reads.

Self-contained: the caller hands in the places and the matcher.
"""

from __future__ import annotations

import contextvars

#: The prefix to put before a relative word (a relative `workdir`, else "") while this call's folder is not certain; None
#: when it is certain.
PREFIX: contextvars.ContextVar[str | None] = contextvars.ContextVar("emporia_reach_prefix", default=None)

#: Whether the call may stand inside a folder protected as a whole. Code execution cannot: it runs in the session's own folder,
#: which no call moves there (a `cd` into the keys is refused, and a pinned command moves no session), and it takes no
#: folder of its own. So a bare name in it (`open('notes.txt')`) is not read as a file of the keys.
INSIDE: contextvars.ContextVar[bool] = contextvars.ContextVar("emporia_reach_inside", default=True)


def downward(*pieces: str) -> list[str]:
    """The parts of the pieces joined, `.` and `name/..` taken back and every step above the start dropped."""
    out: list[str] = []
    for piece in pieces:
        for part in piece.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                del out[-1:]
            else:
                out.append(part)
    return out


def folders(parts: list[str], targets, match, unknown: str) -> list[str]:
    """The folders A from which `parts` stays on the way to a target. `targets` are (absolute parts, whether it is a folder
    protected as a whole); `match(word part, target part)` is the guard's own; `unknown` is the mark of a piece nobody can
    spell, which may hold a slash, so what follows it is not held to the way."""
    found: dict[str, None] = {}
    for target, whole in targets:
        for start in range(len(target) + 1):
            if start == len(target) and not (whole and INSIDE.get()):
                continue
            for word, step in zip(parts, target[start:], strict=False):
                if not match(word, step):
                    break
                if unknown in word:
                    found["/" + "/".join(target[:start])] = None
                    break
            else:
                found["/" + "/".join(target[:start])] = None
    return list(found)
