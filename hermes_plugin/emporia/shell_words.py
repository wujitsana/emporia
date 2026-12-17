"""What a shell word means: its value, as far as the text spells it (design section 1.3).

resolve(word, consts, homes) turns a shell_ast.Word into a Value:

* spelled   every part is a literal after quote removal: one string.
* finite    literals, braces and finite constants that give at most 64 strings; each one is judged.
* unspelled anything else (a glob, a substitution, arithmetic, a parameter nothing assigned, an oversized brace list). It
            keeps patterns: the literal pieces with WILD for each unknown piece.

consts maps a name to the tuple of strings a local assignment gave it; homes maps HOME, HERMES_HOME, PWD to the
hook process's values (used only when use_homes is set: path rules). Also here: the evaluation of printf and
echo -e text, and the brace expansion the shell does on an unquoted word.

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file). No regular expression runs over
a whole text; every bound is a count.
"""

from __future__ import annotations

import re

from typing import NamedTuple

WILD = "\x00"                      # stands for an unknown piece inside a pattern
MAX_ALTERNATIVES = 64              # brace results a word may have
MAX_WORD = 4_096                   # characters of a word matched as a path or a CLI word
MAX_BRACE_DEPTH = 16
MAX_BRACE_WORD = 512               # characters of a word that is brace-expanded
_SPELLED, _FINITE, _UNSPELLED = "spelled", "finite", "unspelled"


class Value(NamedTuple):
    kind: str                       # "spelled", "finite" or "unspelled"
    texts: tuple[str, ...]          # the strings of a spelled or finite value
    patterns: tuple[str, ...]       # the patterns of an unspelled value (WILD for each unknown piece)
    #: The patterns whose every WILD is one glob sign (*, ?, [...], never **) and no unknown piece: a shell's glob, which
    #: stays inside one path part. Only the path rule reads it (guard_paths._pattern); a pattern not in it is read as before.
    slash_free: frozenset = frozenset()

    @property
    def spelled(self) -> bool:
        return self.kind == _SPELLED

    @property
    def known(self) -> bool:
        """Spelled or finite: every string it can be is in texts."""
        return self.kind != _UNSPELLED

    @property
    def text(self) -> str:
        """The one string of a spelled value (the first of a finite one; '' for an unspelled one)."""
        return self.texts[0] if self.texts else ""

    @property
    def any_pattern(self) -> tuple[str, ...]:
        """The strings to match against: texts when known, else patterns."""
        return self.texts if self.known else self.patterns


def spelled(text: str) -> Value:
    return Value(_SPELLED, (text,), ())


def unspelled(*patterns: str) -> Value:
    return Value(_UNSPELLED, (), tuple(patterns) or (WILD,))


def has_wild(text: str) -> bool:
    return WILD in text


def glob_text(pattern: str) -> str:
    """A pattern with WILD as the glob sign *, for fnmatch."""
    return pattern.replace(WILD, "*")


def _substituted(script) -> str | None:
    """The value of a command substitution of one echo, printf, dirname or basename over literal words (a pure function of the
    text), else None."""
    try:
        if len(script.items) != 1 or len(script.items[0].cmds) != 1:
            return None
        cmd = script.items[0].cmds[0]
        if cmd.assigns:
            return None
        if cmd.redirs:                     # a substitution of cat over a here-document or a here-string: the text it spells
            red = cmd.redirs[0]
            if len(cmd.redirs) != 1 or red.here is None or [literal(w) for w in cmd.words] != ["cat"]:
                return None
            if red.here.string is not None:
                value = literal(red.here.string)
                return value if value is not None and WILD not in value else None
            if red.here.parts and any(p[0] in ("S", "V", "A") for p in red.here.parts):
                return None                # an unquoted here-document with an expansion in it: not spelled
            return red.here.body.rstrip("\n") if red.here.closed else None
        words = [literal(w) for w in cmd.words]
    except AttributeError:
        return None
    if not words or any(w is None for w in words) or any(w.parts and w.parts[0][0] == "T" and set(w.parts[0][1].lstrip("~") if w.parts[0][1][:2] in ("~", "~/") or w.parts[0][1] == "~" else w.parts[0][1]) & set("*?[{~") for w in cmd.words):
        return None
    name, args = words[0], words[1:]
    if name == "echo":
        while args and args[0] in ("-n", "-e", "-E"):
            args = args[1:]
        return " ".join(args)
    if name == "printf":                   # a substitution of printf her%s mes: what it prints, less the newlines it drops
        if args[:1] == ["--"]:
            args = args[1:]
        if args and not args[0].startswith("-"):
            return printf_text(args[0], list(args[1:]))[0].rstrip("\n")
        return None
    if name == "find" and args and not args[0].startswith("-"):
        roots = [a for a in args[:next((i for i, a in enumerate(args) if a.startswith(("-", "!", "("))), len(args))] if a]
        if roots:
            return " ".join(r.rstrip("/") + "/" + WILD for r in roots)      # the names find prints lie under the folders it walks
    if name in ("dirname", "basename") and len(args) == 1 and args[0]:
        path = args[0].rstrip("/") or "/"
        head, _, tail = path.rpartition("/")
        return (head or ("/" if path.startswith("/") else ".")) if name == "dirname" else tail
    return None


# -- items: a word as a list of single characters and atoms ----------------------------------------------------------------
# ("u", ch) an unquoted literal character; ("q", ch) a quoted or escaped one; ("a", Value) a part that stands for a value;
# ("x", None) an unknown piece (a pattern atom).
def _items(word, consts: dict, homes: dict, use_homes: bool) -> list:
    items: list = []
    for index, part in enumerate(word.parts):
        kind = part[0]
        if kind == "T":
            text = part[1]
            if text[-1:] in ("+", "@", "!") and index + 1 < len(word.parts) and word.parts[index + 1][0] == "X":
                text = text[:-1]                          # +(x), @(x), !(x): the sign belongs to the group, which is one unknown piece
            if index == 0 and text.startswith("~"):
                slash = text.find("/")
                user = text[1:slash] if slash >= 0 else text[1:]
                home = homes.get("HOME") if use_homes and not user else None
                if home is not None:
                    items.append(("a", spelled(home)))
                else:
                    items.append(("x", None))
                text = text[slash:] if slash >= 0 else ""
            items.extend(("u", c) for c in text)
        elif kind == "Q":
            items.extend(("q", c) for c in part[1])
        elif kind == "V":
            name, rest = part[1], part[3]
            if not rest and name in consts:
                value = consts[name]
                items.append(("a", Value(_SPELLED if len(value) == 1 else _FINITE, tuple(value), ())))
            elif use_homes and name in homes and name not in consts:
                # every operator form (${H:?}, ${H:-d}, ${H#x}, ${H@Q}, ${!H}) names the home when the variable is set; only
                # the length form ${#H} is a number (the parser marks it flag, the one operator part it makes)
                items.append(("x", None) if rest and rest[0] == ("O", "flag") else ("a", spelled(homes[name])))
            elif rest and (alts := _operate(name, rest, consts, homes, use_homes)) is not None:
                items.append(("a", Value(_SPELLED if len(alts) == 1 else _FINITE, tuple(alts), ())))
            else:
                items.append(("x", None))
        elif kind == "S" and (value := _substituted(part[1])) is not None:
            items.append(("a", spelled(value)))
        else:                      # S, A, P, X, R, O: a value the text does not spell
            items.append(("x", None))
    return items


#: The operators of ${name OP arg} the reading works out on a value the text spells, longest first (red-team 12-16: any operator
#: on a local constant made it unknown, so k=<keys>; cat ${k%z} passed).
_OPERATORS = (":-", ":=", ":+", ":?", "%%", "##", "//", "/#", "/%", ",,", "^^", "-", "=", "+", "?", "%", "#", "/", ",", "^", "@", ":")
_SLICE = re.compile(r"^\s*(-?\d+)\s*(?::\s*(-?\d+)\s*)?$")


def _glob_regex(pattern: str) -> str:
    """A bash pattern (WILD and * any run, ? one character) as a regular expression body."""
    out = []
    for c in pattern:
        out.append(".*" if c in ("*", WILD) else "." if c == "?" else re.escape(c))
    return "".join(out)


def _remove(value: str, op: str, pattern: str) -> str:
    rx = re.compile(_glob_regex(pattern), re.S)
    if op in ("#", "##"):
        ends = range(len(value) + 1) if op == "#" else range(len(value), -1, -1)
        return next((value[e:] for e in ends if rx.fullmatch(value[:e])), value)
    starts = range(len(value), -1, -1) if op == "%" else range(len(value) + 1)
    return next((value[:s] for s in starts if rx.fullmatch(value[s:])), value)


def _replace(value: str, op: str, arg: str) -> str:
    pat, _, rep = arg.partition("/")
    pat, rep = pat.replace("\x01", "/"), rep.replace("\x01", "/")
    if not pat:
        return value
    body = _glob_regex(pat)
    rx = re.compile(("^" if op == "/#" else "") + "(?:" + body + ")" + ("$" if op == "/%" else ""), re.S)
    return rx.sub(lambda _m: rep, value, count=0 if op == "//" else 1)


class _Parts(NamedTuple):
    """A word made of parts (the argument of an operator), read as resolve reads a parsed word."""
    parts: list


def _split_replace(parts: list, consts: dict, homes: dict, use_homes: bool) -> tuple:
    """The pattern and the replacement of ${name/PAT/REP}: split at the first slash no quote or backslash protects (a quoted
    slash, ${x//\\// }, belongs to the pattern). Each side's strings; (None, None) when a side is not spelled."""
    left: list = []
    right: list | None = None
    for part in parts:
        if right is None and part[0] == "T" and "/" in part[1]:
            before, _, after = part[1].partition("/")
            left += [("T", before)] if before else []
            right = [("T", after)] if after else []
        elif right is None:
            left.append(part)
        else:
            right.append(part)
    sides = []
    for side in (left, right or []):
        v = resolve(_Parts(side), consts, homes, use_homes) if side else Value(_SPELLED, ("",), ())
        if not v.known:
            return None, None
        sides.append([s.replace("/", "\x01") for s in v.texts])
    return sides[0], sides[1]


def _operate(name: str, rest: list, consts: dict, homes: dict, use_homes: bool) -> list[str] | None:
    """The strings ${name OP arg} can be (WILD for an unknown piece), or None when the reading does not work it out."""
    def base_of(n):
        if n in consts:
            return list(consts[n])
        if use_homes and n in homes:
            return [homes[n]]
        return None
    if rest == [("O", "indirect")]:                   # ${!n}: the variable n names
        names = base_of(name)
        if names and len(names) == 1 and re.fullmatch(r"[A-Za-z_]\w*", names[0]):
            return base_of(names[0])
        return None
    if not rest or rest[0][0] != "T":
        return None
    head = rest[0][1]
    op = next((o for o in _OPERATORS if head.startswith(o)), None)
    if op is None:
        return None
    arg_word = _Parts([("T", head[len(op):])] + list(rest[1:])) if head[len(op):] else _Parts(list(rest[1:]))
    arg = resolve(arg_word, consts, homes, use_homes) if arg_word.parts else Value(_SPELLED, ("",), ())
    args = list(arg.texts) if arg.known else list(arg.patterns)
    base = base_of(name)
    out: list[str] = []
    if op in (":-", ":=", "-", "="):
        if base is None:
            out = [WILD, *args]                          # set to something not known, or not set: the default
        else:
            for b in base:
                out += args if (b == "" and op.startswith(":")) else [b]
    elif op in (":+", "+"):
        out = ["", *args] if base is None else [x for b in base for x in (args if (b != "" or op == "+") else [""])]
    elif base is None:
        return None
    elif op in (":?", "?"):
        out = base
    elif op in ("%", "%%", "#", "##"):
        out = [_remove(b, op, a) for b in base for a in args]
    elif op in ("/", "//", "/#", "/%"):
        pat, rep = _split_replace([("T", head[len(op):])] + list(rest[1:]), consts, homes, use_homes)
        if pat is None:
            return None
        out = [_replace(b, op, pa + "/" + r) for b in base for pa in pat for r in rep]
    elif op in (",,", "^^", ",", "^") and args == [""]:
        f = {",,": str.lower, "^^": str.upper, ",": lambda s: s[:1].lower() + s[1:], "^": lambda s: s[:1].upper() + s[1:]}[op]
        out = [f(b) for b in base]
    elif op == "@" and args and args[0] in ("U", "L", "u", "E", "Q"):
        f = {"U": str.upper, "L": str.lower, "u": lambda s: s[:1].upper() + s[1:], "E": lambda s: s, "Q": lambda s: "'" + s + "'"}[args[0]]
        out = [f(b) for b in base]
    elif op == ":" and len(args) == 1 and (m := _SLICE.match(args[0])):
        start, length = int(m.group(1)), m.group(2)
        for b in base:
            s = start if start >= 0 else max(len(b) + start, 0)
            if length is None:
                out.append(b[s:])
            else:
                n = int(length)
                out.append(b[s:s + n] if n >= 0 else b[s:len(b) + n])
    else:
        return None
    out = list(dict.fromkeys(out))
    return out[:MAX_ALTERNATIVES] if out else None


def _find_brace(items: list, start: int) -> tuple[int, int, list[int]] | None:
    """(open, close, top-level comma positions) of the first unquoted {...} at or after start whose body has a top-level
    comma or a .. (a brace expansion), else None."""
    n = len(items)
    i = start
    while i < n:
        if items[i] == ("u", "{"):
            depth, j, commas = 1, i + 1, []
            while j < n and depth:
                it = items[j]
                if it == ("u", "{"):
                    depth += 1
                elif it == ("u", "}"):
                    depth -= 1
                elif it == ("u", ",") and depth == 1:
                    commas.append(j)
                j += 1
            if not depth:
                body = items[i + 1:j - 1]
                if commas or _sequence(body) is not None or _has_dots(body):
                    return i, j - 1, commas
            i += 1
            continue
        i += 1
    return None


def _has_dots(body: list) -> bool:
    return any(body[k] == ("u", ".") and body[k + 1:k + 2] == [("u", ".")] for k in range(len(body) - 1))


def _sequence(body: list) -> list[str] | None:
    """The strings of a sequence body (1..3, a..e, 01..10, 1..9..2) or None (not one, or past the cap)."""
    if any(it[0] != "u" for it in body):
        return None
    text = "".join(it[1] for it in body)
    parts = text.split("..")
    if len(parts) not in (2, 3) or not all(parts):
        return None
    try:
        step = int(parts[2]) if len(parts) == 3 else 1
        lo, hi = int(parts[0]), int(parts[1])
    except ValueError:
        if len(parts[0]) == 1 and len(parts[1]) == 1 and parts[0].isalpha() and parts[1].isalpha():
            lo, hi = ord(parts[0]), ord(parts[1])
            try:
                step = int(parts[2]) if len(parts) == 3 else 1
            except ValueError:
                return None
            step = abs(step) or 1
            rng = range(lo, hi + 1, step) if lo <= hi else range(lo, hi - 1, -step)
            return [chr(c) for c in rng] if len(rng) <= MAX_ALTERNATIVES else []
        return None
    step = abs(step) or 1
    rng = range(lo, hi + 1, step) if lo <= hi else range(lo, hi - 1, -step)
    if len(rng) > MAX_ALTERNATIVES:
        return []
    pad = max(len(parts[0]), len(parts[1])) if (parts[0].lstrip("-").startswith("0") and len(parts[0].lstrip("-")) > 1) or \
        (parts[1].lstrip("-").startswith("0") and len(parts[1].lstrip("-")) > 1) else 0
    return [str(c).zfill(pad) if pad else str(c) for c in rng]


def _expand(items: list, depth: int = 0) -> list[list] | None:
    """The brace expansions of an item list (each a list of items), or None when there are more than the cap."""
    found = _find_brace(items, 0) if depth <= MAX_BRACE_DEPTH else None
    if found is None:
        return [items]
    lo, hi, commas = found
    body = items[lo + 1:hi]
    prefix, suffix = items[:lo], items[hi + 1:]
    if commas:
        cuts = [lo] + commas + [hi]
        alts = [items[cuts[k] + 1:cuts[k + 1]] for k in range(len(cuts) - 1)]
    else:
        seq = _sequence(body)
        if seq is None:                                     # dots, but no sequence: a literal brace word
            rest = _expand(suffix, depth + 1)
            if rest is None:
                return None
            return [prefix + [items[lo]] + body + [items[hi]] + r for r in rest]
        if not seq:
            return None
        alts = [[("u", c) for c in s] for s in seq]
    out: list[list] = []
    tails = _expand(suffix, depth + 1)
    if tails is None:
        return None
    for alt in alts:
        for expanded in _expand(alt, depth + 1) or []:
            for tail in tails:
                out.append(prefix + expanded + tail)
                if len(out) > MAX_ALTERNATIVES:
                    return None
    return out


def _atoms(items: list) -> list[list] | None:
    """Replace each ("a", finite Value) by its strings (a product), capped; None past the cap."""
    results: list[list] = [[]]
    for it in items:
        if it[0] == "a":
            if len(it[1].texts) == 1:                    # one string: appended in place (a new row per atom would be quadratic in the atoms)
                tail = [("q", c) for c in it[1].texts[0]]
                for r in results:
                    r.extend(tail)
                continue
            nxt = []
            for text in it[1].texts:
                for r in results:
                    nxt.append(r + [("q", c) for c in text])
            results = nxt
            if len(results) > MAX_ALTERNATIVES:
                return None
        else:
            for r in results:
                r.append(it)
    return results


def _glob_end(items: list, i: int) -> int:
    """Where an unquoted bracket class that starts at items[i] ends (past its ]), or -1 when none closes it."""
    j = i + 1
    if j < len(items) and items[j] in (("u", "!"), ("u", "^")):
        j += 1
    if j < len(items) and items[j] == ("u", "]"):
        j += 1
    while j < len(items):
        if items[j] in (("u", "["), ("q", "[")) and j + 1 < len(items) and items[j + 1][1] in ":.=":
            mark = items[j + 1][1]                       # [:alpha:], [.x.], [=x=]: a class inside the class, closed by its own mark and ]
            k = j + 2
            while k + 1 < len(items) and not (items[k][1] == mark and items[k + 1] == ("u", "]")):
                k += 1
            if k + 1 < len(items):
                j = k + 2
                continue
        if items[j] == ("u", "]"):
            return j + 1
        j += 1
    return -1


def _flatten(items: list, split: bool = False) -> tuple[str, bool, bool]:
    """(the text of an item list with WILD for each unknown piece or glob, whether anything was unknown, whether every WILD
    is a glob sign that stays inside one path part: no unknown piece and no **). split: a class that spans a slash is read
    as a shell that splits at slashes first reads it (the [ one sign, the rest path text); without it, as one sign."""
    out: list[str] = []
    unknown = False
    slash_free = True
    i, n = 0, len(items)
    while i < n:
        kind, c = items[i]
        if kind == "x" or c == WILD or (kind == "u" and c in "*?"):
            if kind != "u" or (c == "*" and i + 1 < n and items[i + 1] == ("u", "*")):
                slash_free = False                                  # an unknown piece may hold a slash; ** is globstar
            out.append(WILD)
            unknown = True
        elif kind == "u" and c == "[":
            end = _glob_end(items, i)
            if end > 0 and any(ch == "/" for _, ch in items[i:end]):
                slash_free = False
            if split and end > 0 and any(ch == "/" for _, ch in items[i:end]):
                # a shell never lets a class span a slash (it matches each part alone): the [ is one sign, and what
                # follows it is read as path text (~/w[$X] with X = x]/../.hermes/keys/id.pri[v names the key)
                out.append(WILD)
                unknown = True
                slash_free = False
                i += 1
                continue
            if end > 0:
                if any(k != "u" for k, _ in items[i:end]):
                    slash_free = False                          # a class holding an unknown or a constant piece: read whole
                out.append(WILD)
                unknown = True
                i = end
                continue
            out.append(c)
        else:
            out.append(c)
        i += 1
    text = "".join(out)
    if WILD + WILD in text:
        slash_free = False                                          # two signs in a row read as one: no longer one part each
    while WILD + WILD in text:
        text = text.replace(WILD + WILD, WILD)
    return text, unknown, slash_free and unknown


def resolve(word, consts: dict | None = None, homes: dict | None = None, use_homes: bool = False) -> Value:
    """The value of a word (see the module text). A word longer than MAX_WORD characters keeps its text
    (the callers match only its first MAX_WORD characters and still read it as a runner string); one with braces past
    MAX_BRACE_WORD characters has each brace as an unknown piece."""
    consts = consts or {}
    homes = homes or {}
    items = _items(word, consts, homes, use_homes)
    if len(items) > MAX_BRACE_WORD and ("u", "{") in items:               # an oversized brace word is not expanded (the cost is
        items = [("x", None) if it in (("u", "{"), ("u", "}")) else it for it in items]   # quadratic): each brace is an unknown piece
    expanded = _expand(items)
    if expanded is None:
        # too many to list: each brace group is one unknown piece, the rest of the word stays (red-team 12-16: a brace of 70 names
        # made <home>/.hermes/{x0,...,keys}/a unknown as a whole)
        pieces, i = [], 0
        while i < len(items):
            found = _find_brace(items, i)
            if found is None:
                pieces.extend(items[i:])
                break
            open_at, close_at, _commas = found
            pieces.extend(items[i:open_at])
            pieces.append(("x", None))
            i = close_at + 1
        flat: list = []
        for it in pieces:                                # a value in it: its one string, or an unknown piece when it has several
            if it[0] == "a":
                flat.extend([("q", c) for c in it[1].texts[0]] if len(it[1].texts) == 1 else [("x", None)])
            else:
                flat.append(it)
        text = _flatten(flat)[0]
        return unspelled(text if WILD in text else WILD)
    texts: list[str] = []
    patterns: list[str] = []
    free: set[str] = set()
    crossing: set[str] = set()
    for alt in expanded:
        flat = _atoms(alt)
        if flat is None:
            return unspelled(WILD)
        for one in flat:
            text, unknown, glob_only = _flatten(one)
            (patterns if unknown else texts).append(text)
            if unknown:
                (free if glob_only else crossing).add(text)
                if ("u", "[") in one and (other := _flatten(one, split=True)[0]) != text:
                    patterns.append(other)                 # ~/w[$X], X = x]/../.hermes/keys/id.pri[v: both readings are judged
                    crossing.add(other)
    if patterns:
        return Value(_UNSPELLED, (), tuple(dict.fromkeys(patterns + texts))[:MAX_ALTERNATIVES], frozenset(free - crossing))
    texts = list(dict.fromkeys(texts))
    return Value(_SPELLED if len(texts) == 1 else _FINITE, tuple(texts), ())


def literal(word) -> str | None:
    """The text of a word of literal parts only (quotes removed, no brace or glob looked at), else None."""
    out = []
    for p in word.parts:
        if p[0] not in ("T", "Q"):
            return None
        out.append(p[1])
    return "".join(out)


# -- printf and echo -e -----------------------------------------------------------------------------------------------------
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "v": "\v", "f": "\f", "b": "\b", "e": "\x1b", "E": "\x1b", "\\": "\\"}
_HEX = "0123456789abcdefABCDEF"


def _escape_at(text: str, i: int) -> tuple[str, int, bool]:
    """(the text, the next position, whether \\c cut the output) of the backslash escape that starts at text[i]."""
    n = len(text)
    if i + 1 >= n:
        return "\\", i + 1, False
    d = text[i + 1]
    if d == "c":
        return "", n, True
    if d in _ESCAPES:
        return _ESCAPES[d], i + 2, False
    if d in "01234567":
        j, digits = i + 2, d
        while j < n and len(digits) < (4 if d == "0" else 3) and text[j] in "01234567":
            digits += text[j]
            j += 1
        return chr(int(digits, 8) & 0xFF), j, False
    if d in "xuU":
        width = {"x": 2, "u": 4, "U": 8}[d]
        j, digits = i + 2, ""
        while j < n and len(digits) < width and text[j] in _HEX:
            digits += text[j]
            j += 1
        if digits:
            code = int(digits, 16)
            return (chr(code) if 0 < code < 0x110000 else ""), j, False
    return "\\" + d, i + 2, False


def escapes(text: str) -> tuple[str, bool]:
    """text with backslash escapes evaluated as printf (and echo -e) do: (the result, whether a \\c cut it short)."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "\\":
            out.append(text[i])
            i += 1
            continue
        piece, i, cut = _escape_at(text, i)
        out.append(piece)
        if cut:
            return "".join(out), True
    return "".join(out), False


def printf_text(fmt: str, args: list[str | None]) -> tuple[str, bool]:
    """What printf FMT ARGS... prints, as far as the text spells it: (text with WILD for an unknown argument, whether it is
    complete). args holds None for an argument the text does not spell. The format is reused while arguments remain."""
    out: list[str] = []
    complete = True
    used = 0
    first = True
    while first or used < len(args):
        first = False
        consumed_here = used
        i, n = 0, len(fmt)
        stop = False
        while i < n and not stop:
            c = fmt[i]
            if c == "\\":
                piece, i, stop = _escape_at(fmt, i)
                out.append(piece)
            elif c == "%":
                j = i + 1
                while j < n and fmt[j] in "-+ #0123456789.*":
                    j += 1
                conv = fmt[j] if j < n else ""
                i = j + 1
                if conv == "%":
                    out.append("%")
                elif conv in "sbcdiouxXeEfgGq":
                    arg = args[used] if used < len(args) else ""
                    used += 1
                    if arg is None:
                        out.append(WILD)
                        complete = False
                    elif conv == "b":
                        text, cut = escapes(arg)
                        out.append(text)
                        stop = cut
                    elif conv == "c":
                        out.append(arg[:1])
                    elif conv in "diouxXeEfgG":
                        out.append(arg if conv in "di" else WILD)
                        complete = complete and conv in "di"
                    else:
                        out.append(arg)
                else:
                    out.append(WILD)
                    complete = False
            else:
                out.append(c)
                i += 1
        if stop or used == consumed_here:
            break
    return "".join(out), complete
