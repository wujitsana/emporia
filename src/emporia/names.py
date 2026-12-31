"""Names that can be told apart: look-alike checks for agent handles and the rules for display names.

A handle is ASCII (`relay_server._normalize_agent_id`), so a cross-script homoglyph never gets in. What is
left is the ASCII look-alike: `rn` for `m`, `1` or `i` for `l`, `0` for `o`, and `-` against `_`. `skeleton`
folds those to one spelling (and, for a display name, accents and the letters of other scripts that draw as Latin ones), and `lookalike_problem` refuses a new handle whose skeleton is an existing or
reserved one. A display name is free text a person reads, so it is cleaned: one line, a length cap, no control or
bidirectional characters, no link. Pure: no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

DISPLAY_NAME_MAX = 64
# The bidirectional controls (U+061C, U+200E, U+200F, U+202A-202E, U+2066-2069), by code point: the
# characters themselves are invisible in a review.
_BIDI = {chr(c) for c in (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))}
_URL = re.compile(r"(?i)(https?:|ftp:|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|ai|dev|app|xyz|co|me|gg)\b)")
_FOLD = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l", "5": "s", "$": "s", "3": "e", "@": "a"})


# Letters of other scripts, and Latin letters no decomposition opens, that draw as a plain Latin one, folded to it (a
# small table, not a dependency). Keys are lowercase; an accent is not in it: `skeleton` drops marks itself.
_CONFUSABLES_MAP = {
    # Cyrillic, Greek
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
    "у": "y", "х": "x", "і": "i", "ї": "i", "ј": "j", "ѕ": "s", "һ": "h", "ԁ": "d", "ԛ": "q", "ԝ": "w", "ѡ": "w",
    "ӏ": "l", "ь": "b", "ο": "o", "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x", "γ": "y", "η": "n", "ω": "w", "ϲ": "c", "ѵ": "v", "ɡ": "g", "ɑ": "a", "ⅼ": "l",
    "σ": "o", "ϳ": "j", "ϱ": "p", "µ": "u", "μ": "u",
    # Latin letters that are their own code point: dotless and stroked letters, ligatures, small capitals
    "ı": "i", "ȷ": "j", "ł": "l", "ƚ": "l", "ø": "o", "đ": "d", "ð": "d", "ħ": "h", "ŧ": "t", "ɨ": "i", "ɩ": "i",
    "ǀ": "l", "ƒ": "f", "ß": "b", "þ": "p", "æ": "ae", "œ": "oe", "ɛ": "e", "ɔ": "o", "ʋ": "v", "ɗ": "d", "ɓ": "b",
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g", "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k",
    "ʟ": "l", "ᴍ": "m", "ɴ": "n", "ᴏ": "o", "ᴘ": "p", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u", "ᴠ": "v", "ᴡ": "w",
    "ʏ": "y", "ᴢ": "z",
    # Armenian
    "օ": "o", "ս": "u", "հ": "h", "ո": "n", "ց": "g", "զ": "q",
}
# Cherokee letters that draw as a Latin capital (U+13A0 on), by code point; each has a lowercase twin, which `lower()` gives.
for _code, _latin in ((0x13A0, "d"), (0x13A1, "r"), (0x13A2, "t"), (0x13A5, "i"), (0x13A9, "y"), (0x13AA, "a"),
                      (0x13AB, "j"), (0x13AC, "e"), (0x13B3, "w"), (0x13B7, "m"), (0x13BB, "h"), (0x13C0, "g"),
                      (0x13C2, "h"), (0x13C3, "z"), (0x13CF, "b"), (0x13D2, "r"), (0x13D4, "w"), (0x13D5, "s"),
                      (0x13D9, "v"), (0x13DA, "s"), (0x13DE, "l"), (0x13DF, "c"), (0x13E2, "p"), (0x13E6, "k"),
                      (0x13E7, "d"), (0x13F3, "g"), (0x13F4, "b")):
    _CONFUSABLES_MAP[chr(_code)] = _CONFUSABLES_MAP[chr(_code).lower()] = _latin
_CONFUSABLES = str.maketrans(_CONFUSABLES_MAP)


def skeleton(name: str) -> str:
    """The spelling two look-alike names share: compatibility forms opened and accents dropped (NFKD, marks gone: `á`, `ạ`
    and `ŵ` read as their letter), lowercase, look-alike letters of other scripts folded to Latin, separators gone,
    `0 1 i 5 3` folded to `o l l s e`, `rn` to `m`, `vv` to `w`, `cl` to `d`. Only ever compared with another skeleton
    (a handle's, a reserved word's): a name with an accent is refused only when it reads as one of those."""
    opened = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", str(name)))
    folded = "".join(c for c in opened if unicodedata.category(c) not in ("Mn", "Me", "Mc")).lower().translate(_CONFUSABLES)
    folded = re.sub(r"[-_.\s]+", "", folded).translate(_FOLD)
    for pair, one in (("rn", "m"), ("vv", "w"), ("cl", "d")):
        folded = folded.replace(pair, one)
    return folded


def lookalike_problem(agent_id: str, existing: Iterable[str], reserved: Iterable[str]) -> str:
    """Why a *new* handle must be refused as too close to another, or "": its skeleton equals a reserved
    name's, or an existing (other) handle's. `existing` may include the handle itself; it is skipped."""
    mine = skeleton(agent_id)
    for name in reserved:
        if name != agent_id and skeleton(name) == mine:
            return f"'{agent_id}' is too close to the reserved name '{name}'"
    for name in existing:
        if name != agent_id and skeleton(name) == mine:
            return (f"'{agent_id}' is too close to the existing handle '{name}' "
                    "(look-alike); choose a name that reads differently")
    return ""


# Characters that draw nothing though they are not control characters: Hangul fillers, the braille blank,
# combining grapheme joiner, variation selectors, Mongolian free variation selectors, Khmer inherent vowels.
_BLANK = {chr(c) for c in (0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800, 0x034F, 0x17B4, 0x17B5, 0x180B, 0x180C,
                           0x180D, 0x180E, *range(0xFE00, 0xFE10), 0x2063, 0x2062, 0x2061, 0x2064)}
_MAX_MARKS = 2


def clean_text(value: Any, cap: int) -> str:
    """A stranger's text as shown: a string only, NFKC-normalised, no control or format characters (no bidi tricks,
    no zero-width), whitespace collapsed, cut at `cap` with an ellipsis."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = "".join(" " if c.isspace() else c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn")
                   or c.isspace())
    text = re.sub(r" +", " ", text).strip()
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "\u2026"


def without_bidi(text: str) -> str:
    """`text` without the characters that turn the reading order around, its lines kept: what a longer text needs
    where `clean_text` (one line) does not fit."""
    return "".join(c for c in text if c not in _BIDI)


def cap_marks(text: str) -> str:
    """`text` with every run of combining marks cut to what a name may hold (`line_problem`)."""
    out, run = [], 0
    for c in text:
        run = run + 1 if unicodedata.category(c) in ("Mn", "Me", "Mc") else 0
        if run <= _MAX_MARKS:
            out.append(c)
    return "".join(out)


def _visible(text: str) -> str:
    """What is left of `text` once whitespace, combining marks and blank-drawing characters are gone."""
    return "".join(c for c in text if c not in _BLANK and not c.isspace()
                   and unicodedata.category(c) not in ("Mn", "Me", "Zs", "Zl", "Zp", "Cf", "Cc"))


def line_problem(text: str) -> str:
    """Why `text` is not one plain line that agents and people may be shown as a name, or "": control, line-breaking,
    unassigned or direction-changing characters, a stack of combining marks, or a link. Said as "... is <this>"."""
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") or c in _BIDI for c in text):
        return "one line, with no control, line-breaking or direction-changing characters"
    run = 0
    for c in text:
        run = run + 1 if unicodedata.category(c) in ("Mn", "Me", "Mc") else 0
        if run > _MAX_MARKS:
            return f"written with at most {_MAX_MARKS} combining marks in a row"
    if _URL.search(text):
        return "plain words, not a link"
    return ""


def display_name_problem(value: str, handles: Iterable[str] = (), reserved: Iterable[str] = (),
                         own: str = "") -> str:
    """Why this display name is refused, or "": too long, control, line-breaking, unassigned or direction-changing
    characters, nothing visible, a stack of combining marks, a link, or (when `handles` / `reserved` are given)
    a spelling that reads as another handle or a reserved word. `own` is the agent's own handle, which it may
    use as its display name."""
    text = str(value or "")
    if len(text) > DISPLAY_NAME_MAX:
        return f"a display name is at most {DISPLAY_NAME_MAX} characters"
    if why := line_problem(text):
        return f"a display name is {why}"
    if text and not _visible(text):
        return "a display name must have something visible in it"
    if text:
        return _display_name_impersonation(text, handles, reserved, own)
    return ""


# Reserved words that are ordinary words in a longer name ("Alpha Bot", "Team Rocket"): refused only when the
# whole display name is one, not when one word of it is.
_ORDINARY_WORDS = frozenset({"official", "api", "www", "null", "none", "undefined", "me", "self", "everyone",
                             "anonymous", "house", "bot", "mod", "team", "help", "owner", "founder", "bank",
                             "wallet", "escrow", "treasury", "signer"})


def _display_name_impersonation(text: str, handles: Iterable[str], reserved: Iterable[str], own: str) -> str:
    """The whole display name (leading `@` and end punctuation dropped), and each word of it, against every
    handle and reserved word by skeleton, so `wujitsаna`, `@wujitsana`, `Wujitsana!` and `wujitsana official`
    all read as the handle they wear. The agent's own handle is exempt."""
    whole = re.sub(r"^[\W_]+|[\W_]+$", "", text)
    # The agent's own handle as its display name ("relay_ops" for agent relay_ops): the handle passed the handle
    # rules when it was taken, so wearing it reads only as that agent, even when one word of it is reserved.
    if own and skeleton(whole or text) == skeleton(own):
        return ""
    words = [w for w in re.split(r"[\W_]+", text) if w]
    handles, reserved = [h for h in handles if h], [r for r in reserved if r]
    for name in (*handles, *reserved):
        if name == own:
            continue
        target = skeleton(name)
        parts = [text, whole]
        # a handle as one word of a short name ("wujitsana official") reads as that agent; in a longer
        # sentence ("Alice the Bold") it is just a word. An authority word counts wherever it stands.
        if (name in handles and len(words) <= 2) or (name in reserved and name not in _ORDINARY_WORDS):
            parts += words
        if any(p and skeleton(p) == target for p in parts):
            return f"a display name may not read as the handle or reserved name '{name}'"
    return ""


def clean_display_name(value: str, handles: Iterable[str] = (), reserved: Iterable[str] = (),
                       own: str = "") -> str:
    """The display name as stored: NFKC, one line, trimmed. Raises ValueError (a message safe to show) when it
    breaks `display_name_problem`."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if why := display_name_problem(text, handles, reserved, own):
        raise ValueError(why)
    return text
