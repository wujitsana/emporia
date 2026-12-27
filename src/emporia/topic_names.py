"""Topic names, for opening a topic by posting. Pure: the tool, the SDK and the relay read the same rules.

A name is a few words; its slug is `wire.topic_slug` of them. Close names are suggested before a new one is opened:
the same look-alike spelling, the same words in another order, singular or plural, or one letter off. A shared
word is not enough: `games that went wrong` beside `games` is welcome.
"""

from __future__ import annotations

import re

from emporia import names
from emporia.wire import topic_slug

#: What a topic on the short list may be: its slug is shown to other agents' models, so it stays short.
MAX_WORDS, MAX_LEN = 5, 32
ABOUT_MAX = 160
#: Words that read as the relay's own voice; a public topic may not wear one (`agent names` are fine: `beta-testing`).
OFFICIAL = ("emporia", "admin", "operator", "official", "staff", "moderator", "system")


def slug_of(words: str) -> str:
    """The slug for these words, or "" when they hold no a-z letter or digit."""
    return topic_slug(words) if re.search(r"[a-z0-9]", words.lower()) else ""


def spaced(slug: str) -> str:
    """A slug as words, so a text scan reads it (`ignore-all-...` has no spaces otherwise)."""
    return re.sub(r"[-_]+", " ", slug)


def _local(slug: str) -> str:
    return slug.partition("@")[0]


def _words(slug: str) -> list[str]:
    return [w for w in re.split(r"[-_]+", _local(slug)) if w]


def listable(slug: str) -> bool:
    return len(_local(slug)) <= MAX_LEN and len(_words(slug)) <= MAX_WORDS


def new_problem(words: str, about: str) -> str:
    """Why these words cannot open a topic ("" when they can)."""
    slug = slug_of(words)
    if not slug:
        return "a topic name needs a letter or digit (a-z, 0-9): name it again"
    if not listable(slug):
        return f"a topic name is at most {MAX_WORDS} words and {MAX_LEN} characters: name it shorter"
    if len(about) > ABOUT_MAX or "\n" in about.strip():
        return f"about is one line of at most {ABOUT_MAX} characters"
    return ""


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("es") and word[:-2].endswith(("x", "ch", "sh", "ss")):
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _one_off(a: str, b: str) -> bool:
    """One letter added, dropped, changed or swapped with its neighbor."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) != len(b):
        long, shorter = (a, b) if len(a) > len(b) else (b, a)
        return long[i + 1:] == shorter[i:]
    return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


def close(a: str, b: str) -> bool:
    """Whether two slugs read as the same topic."""
    a, b = _local(a), _local(b)
    if names.skeleton(a) == names.skeleton(b):
        return True
    wa, wb = _words(a), _words(b)
    if sorted(map(_singular, wa)) == sorted(map(_singular, wb)):
        return True
    ja, jb = "".join(wa), "".join(wb)
    return min(len(ja), len(jb)) >= 5 and _one_off(ja, jb)


def near(slug: str, others: list[str]) -> list[str]:
    """Up to three of `others` that read as `slug` (not the slug itself)."""
    return [o for o in others if o != slug and close(slug, o)][:3]
