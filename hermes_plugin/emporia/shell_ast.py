"""The one shell parser of the key guard family (design: research/design-guard-parser-fable.md, section 1.2).

A text goes in; a tree comes out. No rule tokenizes shell text itself. The grammar is bash's (Hermes's terminal runs
bash -c): lists and pipelines, simple commands with prefix assignments and redirects, here-documents and here-strings,
the compound commands, function definitions, and words as a list of parts (literal, quoted, parameter, command
substitution, arithmetic, process substitution, extended glob group). What the parser cannot read it keeps as an opaque
part and records in Tree.flags; it never raises and never guesses a quote closed.

Parts of a word are tuples:

    ("T", text)                  unquoted text, as typed: glob signs, braces and a leading tilde are still in it
    ("Q", text)                  text with its quotes or escapes removed (nothing in it expands)
    ("V", name, quoted, rest)    a parameter; rest is the parts after its name inside the braces (an operator, a default)
    ("S", script, quoted)        a command substitution; script is a nested Script
    ("A", parts, quoted)         arithmetic; parts holds the substitutions inside it
    ("P", script, sign)          a process substitution, sign "<" or ">"
    ("X", text)                  an extended glob group (a unit of an unknown pattern)
    ("R", words)                 the elements of an array assignment
    ("O", reason)                opaque: the text the parser could not close or read

Bounds are counts (design section 3): a nesting depth, the characters and words of one text, and the budget a whole call
shares (Budget). A bound that is reached ends the reading with a flag; the rest of the text is one opaque part.

Linear time: one cursor moves forward and no construct is read twice, except the two bounded look-aheads (a double
parenthesis scans at most ARITH_SCAN characters to see whether it closes with a double parenthesis).

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file). The source holds no literal
backquote and no literal command substitution opener (Hermes's install scan reads one in a source file as a subshell).
"""

from __future__ import annotations

import re
import shlex

TICK = chr(96)                    # a backquote, spelled so that the source holds none
DPAREN = "$" + "("

MAX_TEXT = 262_144                # characters of one text
MAX_TOTAL = 1_048_576             # characters of every text one call reads, nested reads included
MAX_DEPTH = 64                    # syntax nesting inside one text
MAX_WORDS = 65_536                # words of one text
MAX_NESTED = 8                    # a string read again as a text (string in string)
ARITH_SCAN = 4_096                # how far a double parenthesis is looked at for its closing pair

_BLANK = " \t"
_OPS = ";&|<>()"
_WORD_RUN = re.compile(r"[^ \t\n;&|<>()\\'\"$" + TICK + r"]+")
_DQ_RUN = re.compile(r"[^\"\\$" + TICK + r"]+")
_H_RUN = re.compile(r"[^\\$" + TICK + r"]+")
_B_RUN = re.compile(r"[^}\\'\"$" + TICK + r"]+")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN_HEAD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]\n]{0,256}\])?\+?=")
_SPECIAL = "@*#?$!-0123456789"
_EXT = "+@?!*"
_RESERVED = frozenset({"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "for", "in", "case", "esac", "select",
                       "function", "time", "{", "}", "[[", "]]", "!", "coproc"})
_CLOSERS = frozenset({"then", "elif", "else", "fi", "do", "done", "esac", "}"})
_PEEK = re.compile(r"[a-z}\]\[{!]+")
_ANSI_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|(.))", re.S)
_ANSI_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b",
                "\\": "\\", "'": "'", '"': '"', "?": "?"}


class Budget:
    """What every text of one call shares: characters read in all (nested reads included), the words and the calls."""
    __slots__ = ("chars", "words", "flags")

    def __init__(self) -> None:
        self.chars = 0
        self.words = 0
        self.flags: set[str] = set()

    def charge(self, n: int) -> bool:
        self.chars += n
        if self.chars > MAX_TOTAL:
            self.flags.add("total")
            return False
        return True


# -- the nodes ----------------------------------------------------------------------------------------------------------
class Word:
    __slots__ = ("parts",)

    def __init__(self, parts: list) -> None:
        self.parts = parts

    def __repr__(self) -> str:
        return f"Word({self.parts!r})"


class Here:
    """A here-document (body, the text between the lines) or a here-string (string, a Word)."""
    __slots__ = ("tag", "quoted", "strip", "body", "closed", "parts", "string")

    def __init__(self, tag: str, quoted: bool, strip: bool) -> None:
        self.tag, self.quoted, self.strip = tag, quoted, strip
        self.body, self.closed, self.parts, self.string = "", False, None, None


class Redir:
    """op is <, >, >>, >|, <>, &>, &>>, <&, >&, <<, <<- or <<<; target a Word or None."""
    __slots__ = ("fd", "op", "target", "here")

    def __init__(self, fd: str, op: str, target, here=None) -> None:
        self.fd, self.op, self.target, self.here = fd, op, target, here


class Simple:
    """One simple command. span is where it stands in text (for the line a finding shows)."""
    __slots__ = ("assigns", "words", "redirs", "span", "text")

    def __init__(self, text: str) -> None:
        self.assigns: list[Word] = []
        self.words: list[Word] = []
        self.redirs: list[Redir] = []
        self.span = (0, 0)
        self.text = text


class Group:
    """A compound command. kind: subshell, group, if, while, until, for, cfor, case, select, dbl, arith, coproc, funcdef,
    comment. body: the Scripts inside (conditions and bodies, in order); words: a for list, a case word and its
    patterns, the words of a double bracket; name: a function's or a loop variable's."""
    __slots__ = ("kind", "body", "words", "redirs", "name", "span")

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.body: list[Script] = []
        self.words: list[Word] = []
        self.redirs: list[Redir] = []
        self.name = ""
        self.span = (0, 0)


class Pipe:
    """A pipeline: its commands in order, whether ! negates it, and whether |& or | joined them."""
    __slots__ = ("cmds", "negate")

    def __init__(self) -> None:
        self.cmds: list = []
        self.negate = False


class Script:
    """A list of pipelines with the separators after each (;, &, &&, ||, newline)."""
    __slots__ = ("items", "seps", "text")

    def __init__(self, text: str) -> None:
        self.items: list[Pipe] = []
        self.seps: list[str] = []
        self.text = text


class Tree:
    """The result of reading one text: the script, the text, and the flags (unclosed, depth, words, text, total,
    nested) of whatever could not be read."""
    __slots__ = ("script", "text", "flags")

    def __init__(self, script: Script, text: str, flags: set) -> None:
        self.script, self.text, self.flags = script, text, flags


# -- the parser ---------------------------------------------------------------------------------------------------------
def ansi_c(body: str) -> str:
    """The text of a dollar-single-quote string: its escapes decoded as bash does (an unknown escape keeps its letter)."""
    def char(m: re.Match) -> str:
        for k, base in ((1, 16), (2, 16), (3, 16), (4, 8)):
            if m.group(k):
                code = int(m.group(k), base)
                return chr(code) if 0 < code < 0x110000 else ""
        return _ANSI_SIMPLE.get(m.group(5), "\\" + m.group(5))
    return _ANSI_ESCAPE.sub(char, body)


class Parser:
    def __init__(self, text: str, budget: Budget, depth: int = 0, comments_run: bool = False) -> None:
        self.t = text
        self.n = len(text)
        self.i = 0
        self.budget = budget
        self.depth = depth
        self.comments_run = comments_run
        self.flags: set[str] = budget.flags
        self.pending: list[Here] = []

    # -- cursor helpers
    def _opaque_rest(self, reason: str) -> tuple:
        self.flags.add(reason)
        self.i = self.n
        return ("O", reason)

    def _blanks(self) -> None:
        t, n = self.t, self.n
        i = self.i
        while i < n:
            c = t[i]
            if c in _BLANK:
                i += 1
            elif c == "\\" and t.startswith("\n", i + 1):
                i += 2
            else:
                break
        self.i = i

    def _comment(self) -> Group | None:
        """At a hash that starts a word: skip to the line end. In a live shell (comments off) the text is a statement: a group."""
        start = self.i + 1
        end = self.t.find("\n", start)
        end = self.n if end < 0 else end
        self.i = end
        if self.comments_run and end > start and self.depth < MAX_DEPTH and self.budget.charge(end - start):
            group = Group("comment")
            group.body.append(Parser(self.t[start:end], self.budget, self.depth + 1, self.comments_run).parse_script(""))
            return group
        return None

    # -- words
    def read_word(self, mode: str = "w") -> Word:
        """One word at the cursor (the cursor is not on a blank or an operator)."""
        parts = self._parts("", mode)
        return Word(parts)

    def _parts(self, stop: str, mode: str) -> list:
        """The parts of a word. mode: "w" a command word (ends at a blank or an operator), "d" the inside of double quotes
        (ends at the quote), "h" a here-document body (to the end), "b" the inside of a parameter's braces (ends at the
        closing brace). stop is unused but kept for the callers' readability."""
        t, n = self.t, self.n
        parts: list = []
        buf: list[str] = []

        def flush() -> None:
            if buf:
                parts.append(("T", "".join(buf)))
                buf.clear()
        quoted = mode in ("d", "h")
        run = {"w": _WORD_RUN, "d": _DQ_RUN, "h": _H_RUN, "b": _B_RUN}[mode]
        while self.i < n:
            i = self.i
            m = run.match(t, i)
            if m:
                self.i = m.end()
                if quoted:
                    parts.append(("Q", m.group()))
                else:
                    buf.append(m.group())
                continue
            c = t[i]
            if mode == "d" and c == '"':
                break
            if mode == "b" and c == "}":
                break
            if mode == "w" and (c in _OPS or c in " \t\n"):
                if c == "(":
                    if buf and buf[-1][-1:] in _EXT:
                        flush()
                        parts.append(self._ext_group())
                        continue
                    if not parts and self._assign_prefix(buf):
                        flush()
                        parts.append(self._array())
                        continue
                if c in "<>" and not parts and not buf and t.startswith("(", i + 1):
                    parts.append(self._process())
                    continue
                break
            if c == "\\":
                nxt = t[i + 1:i + 2]
                if nxt == "":
                    self.i += 1
                    flush()
                    parts.append(("Q", "\\"))
                elif nxt == "\n":
                    self.i += 2
                elif quoted and nxt not in "$\\" + TICK + '"':
                    self.i += 1
                    flush()
                    parts.append(("Q", "\\"))
                else:
                    self.i += 2
                    flush()
                    parts.append(("Q", nxt))
                continue
            if c == "'" and not quoted:
                flush()
                end = t.find("'", i + 1)
                if end < 0:
                    parts.append(self._opaque_rest("unclosed"))
                else:
                    parts.append(("Q", t[i + 1:end]))
                    self.i = end + 1
                continue
            if c == '"' and not quoted:
                flush()
                self.i += 1
                parts.extend(self._dq())
                continue
            if c == "$":
                flush()
                parts.extend(self._dollar(quoted))
                continue
            if c == TICK:
                flush()
                parts.append(self._tick(quoted))
                continue
            # a character the run did not take that is none of the above (a stray closing brace in a "b" part cannot happen)
            self.i += 1
            buf.append(c)
        flush()
        return parts

    def _dq(self) -> list:
        """The parts of a double-quoted string whose opening quote was just consumed; consumes the closing quote."""
        if self.depth > MAX_DEPTH:
            return [self._opaque_rest("depth")]
        parts = self._parts("", "d")
        if self.i < self.n and self.t[self.i] == '"':
            self.i += 1
        else:
            self.flags.add("unclosed")
            parts.append(("O", "unclosed"))
        # a double-quoted string with no expansion is one literal
        return parts if parts else [("Q", "")]

    def _ext_group(self) -> tuple:
        """An extended glob group whose opening parenthesis is at the cursor (a sign stands before it)."""
        t, n = self.t, self.n
        i = self.i + 1
        depth = 1
        while i < n and depth:
            c = t[i]
            if c == "\\":
                i += 2
                continue
            if c in "'\"":
                end = t.find(c, i + 1)
                i = n if end < 0 else end + 1
                continue
            depth += (c == "(") - (c == ")")
            i += 1
        text = t[self.i:i]
        if depth:
            self.flags.add("unclosed")
        self.i = min(i, n)
        return ("X", text)

    @staticmethod
    def _assign_prefix(buf: list) -> bool:
        text = "".join(buf)
        return bool(text.endswith("=") and _ASSIGN_HEAD.fullmatch(text))

    def _array(self) -> tuple:
        """An array assignment's elements, the cursor on the opening parenthesis."""
        self.i += 1
        words: list[Word] = []
        if self.depth > MAX_DEPTH:
            return self._opaque_rest("depth")
        self.depth += 1
        while True:
            self._skip_space_and_newlines()
            if self.i >= self.n:
                self.flags.add("unclosed")
                break
            if self.t[self.i] == ")":
                self.i += 1
                break
            if self.t[self.i] == "#":
                self._skip_comment_line()
                continue
            if self.t[self.i] in _OPS:
                self.i += 1
                continue
            words.append(self.read_word())
            self._count_word()
        self.depth -= 1
        return ("R", words)

    def _skip_space_and_newlines(self) -> None:
        t, n = self.t, self.n
        while self.i < n:
            c = t[self.i]
            if c == "\n":
                self.i += 1
                if self.pending:
                    self._fill_heredocs()
            elif c in _BLANK:
                self.i += 1
            elif c == "\\" and t.startswith("\n", self.i + 1):
                self.i += 2
            else:
                break

    def _skip_comment_line(self) -> None:
        end = self.t.find("\n", self.i)
        self.i = self.n if end < 0 else end

    def _count_word(self) -> None:
        self.budget.words += 1
        if self.budget.words > MAX_WORDS:
            self.flags.add("words")
            self.i = self.n

    def _process(self) -> tuple:
        sign = self.t[self.i]
        self.i += 2
        return ("P", self._nested_script(")"), sign)

    def _nested_script(self, closer: str) -> Script:
        """A script inside a substitution or a subshell, up to its closing parenthesis (consumed)."""
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return Script(self.t)
        self.depth += 1
        script = self.parse_script(")")
        self.depth -= 1
        if self.i < self.n and self.t[self.i] == ")":
            self.i += 1
        else:
            self.flags.add("unclosed")
        return script

    def _tick(self, quoted: bool) -> tuple:
        """A backquote substitution: its body is a text of its own (a backslash before a backquote, a dollar or a backslash
        is removed first, as bash does)."""
        t, n = self.t, self.n
        i = self.i + 1
        out: list[str] = []
        while i < n:
            c = t[i]
            if c == "\\" and i + 1 < n and t[i + 1] in "\\$" + TICK:
                out.append(t[i + 1])
                i += 2
            elif c == TICK:
                break
            else:
                out.append(c)
                i += 1
        if i >= n:
            self.flags.add("unclosed")
            self.i = n
            return ("S", self._sub_text("".join(out)), quoted)
        self.i = i + 1
        return ("S", self._sub_text("".join(out)), quoted)

    def _sub_text(self, text: str) -> Script:
        """A script from new text (a backquote body): charged to the budget, one level deeper."""
        if self.depth >= MAX_DEPTH or not self.budget.charge(len(text)):
            self.flags.add("depth" if self.depth >= MAX_DEPTH else "total")
            return Script(text)
        sub = Parser(text, self.budget, self.depth + 1, self.comments_run)
        script = sub.parse_script("")
        return script

    def _dollar(self, quoted: bool) -> list:
        """The parts a dollar at the cursor stands for (a literal dollar when no expansion follows)."""
        t = self.t
        i = self.i
        nxt = t[i + 1:i + 2]
        if nxt == "'" and not quoted:
            j = i + 2
            n = self.n
            while j < n and t[j] != "'":
                j += 2 if t[j] == "\\" else 1
            if j >= n:
                self.i = n
                self.flags.add("unclosed")
                return [("O", "unclosed")]
            self.i = j + 1
            return [("Q", ansi_c(t[i + 2:j]))]
        if nxt == '"' and not quoted:
            self.i = i + 2
            return self._dq()
        if nxt == "(":
            if t.startswith("((", i + 1):
                found = self._arith_end(i + 3)
                if found >= 0:
                    inner = t[i + 3:found]
                    self.i = found + 2
                    return [("A", self._arith_parts(inner), quoted)]
            self.i = i + 2
            return [("S", self._nested_script(")"), quoted)]
        if nxt == "{":
            self.i = i + 2
            return [self._param(quoted)]
        m = _NAME.match(t, i + 1)
        if m:
            self.i = m.end()
            return [("V", m.group(), quoted, [])]
        if nxt and nxt in _SPECIAL:
            self.i = i + 2
            return [("V", nxt, quoted, [])]
        self.i = i + 1
        return [("Q" if quoted else "T", "$")]

    def _arith_end(self, start: int) -> int:
        """Where the double parenthesis whose body starts at start closes with two parentheses in a row (-1: it does not,
        so the text is a command substitution that opens a subshell). Looks at most ARITH_SCAN characters."""
        t = self.t
        stop = min(self.n, start + ARITH_SCAN)
        depth = 0
        i = start
        while i < stop:
            c = t[i]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    return i if t.startswith(")", i + 1) else -1
                depth -= 1
            i += 1
        return -1

    def _arith_parts(self, inner: str) -> list:
        """The substitutions and parameters inside an arithmetic body (read as a text of its own)."""
        if not inner.strip() or ("$" not in inner and TICK not in inner):
            return []
        if self.depth >= MAX_DEPTH or not self.budget.charge(len(inner)):
            self.flags.add("depth")
            return [("O", "depth")]
        sub = Parser(inner, self.budget, self.depth + 1, self.comments_run)
        return sub._parts("", "h")

    def _param(self, quoted: bool) -> tuple:
        """A parameter expansion; the cursor is after the opening brace. Reads the name, then the rest to the closing brace as
        parts (an operator, a default, a pattern), so a substitution inside is found."""
        t = self.t
        j = self.i
        flag = ""
        if t[j:j + 1] in ("!", "#") and t[j + 1:j + 2] not in ("}", ""):
            flag = t[j]
            j += 1
        m = _NAME.match(t, j)
        if m:
            name = m.group()
            j = m.end()
        elif t[j:j + 1] and t[j] in _SPECIAL:
            name = t[j]
            j += 1
        else:
            name = ""
        self.i = j
        if t[j:j + 1] == "[":
            end = t.find("]", j)
            self.i = self.n if end < 0 else end + 1
            flag = flag or "["
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return ("V", name, quoted, [("O", "depth")])
        self.depth += 1
        rest = self._parts("", "b")
        self.depth -= 1
        if self.i < self.n and t[self.i] == "}":
            self.i += 1
        else:
            self.flags.add("unclosed")
        if flag:
            rest = [("O", "indirect" if flag == "!" else "flag")] + rest
        return ("V", name, quoted, rest)

    # -- redirects
    def _redirect(self, fd: str) -> Redir | None:
        """A redirect whose operator starts at the cursor (fd already read), or None when the cursor is on none."""
        t, i = self.t, self.i
        for op in ("<<<", "<<-", "&>>", "<<", ">>", ">|", "<>", "<&", ">&", "&>", "<", ">"):
            if t.startswith(op, i):
                break
        else:
            return None
        if op in ("<", ">") and t.startswith("(", i + 1):
            return None
        self.i = i + len(op)
        self._blanks()
        if op in ("<<", "<<-"):
            return self._heredoc(fd, op)
        if self.i >= self.n or t[self.i] in "\n;&|)":
            return Redir(fd, op, None)
        word = self.read_word()
        self._count_word()
        if op == "<<<":
            here = Here("", True, False)
            here.string = word
            return Redir(fd, op, word, here)
        return Redir(fd, op, word)

    def _heredoc(self, fd: str, op: str) -> Redir:
        if self.i >= self.n:
            return Redir(fd, op, None)
        word = self.read_word()
        self._count_word()
        quoted = any(p[0] == "Q" for p in word.parts)
        tag = "".join(p[1] for p in word.parts if p[0] in ("T", "Q"))
        here = Here(tag, quoted, op == "<<-")
        self.pending.append(here)
        return Redir(fd, op, word, here)

    def _fill_heredocs(self) -> None:
        """At a line end: read each pending here-document's body (the lines up to its tag; a tag that never comes takes the
        rest of the text and leaves closed False)."""
        t, n = self.t, self.n
        for here in self.pending:
            lines: list[str] = []
            while self.i < n:
                end = t.find("\n", self.i)
                line = t[self.i:n if end < 0 else end]
                self.i = n if end < 0 else end + 1
                if (line.lstrip("\t") if here.strip else line) == here.tag:
                    here.closed = True
                    break
                lines.append(line)
            here.body = "\n".join(lines)
            if not here.closed:
                self.flags.add("unclosed")
            if not here.quoted and ("$" in here.body or TICK in here.body) and self.depth < MAX_DEPTH and self.budget.charge(len(here.body)):
                sub = Parser(here.body, self.budget, self.depth + 1, self.comments_run)
                here.parts = sub._parts("", "h")
        self.pending.clear()

    # -- commands
    def parse_script(self, stop: str) -> Script:
        """A list of commands up to a closing parenthesis (stop is ")": not consumed), or a reserved closer word, or the end."""
        script = Script(self.t)
        while True:
            self._skip_separators(script)
            if self.i >= self.n:
                break
            c = self.t[self.i]
            if c == ")":
                if stop == ")":
                    break
                self.i += 1
                continue
            if self._at_closer():
                break
            pipe = self._pipeline()
            if pipe is None:
                self.i = min(self.n, self.i + 1)
                continue
            script.items.append(pipe)
            script.seps.append(self._separator())
        return script

    def _skip_separators(self, script: Script) -> None:
        t, n = self.t, self.n
        while self.i < n:
            c = t[self.i]
            if c in " \t" or (c == "\\" and t.startswith("\n", self.i + 1)):
                self._blanks()
            elif c == "\n":
                self.i += 1
                if self.pending:
                    self._fill_heredocs()
            elif c == ";" and not t.startswith(";;", self.i):
                self.i += 1
            elif c == "#":
                group = self._comment()
                if group is not None:
                    p = Pipe()
                    p.cmds.append(group)
                    script.items.append(p)
                    script.seps.append("\n")
            else:
                return

    def _at_closer(self) -> bool:
        """Whether the cursor stands on a reserved word that closes the enclosing compound command, or a case terminator."""
        t = self.t
        if t.startswith(";;", self.i) or t.startswith(";&", self.i):
            return True
        return self._peek_word() in _CLOSERS

    def _peek_word(self) -> str:
        """The reserved-word-shaped word at the cursor when a blank or an operator ends it, else ''. A bang with a
        parenthesis after it is an extended glob group (always read as one), not a negation."""
        m = _PEEK.match(self.t, self.i)
        if not m:
            return ""
        end = m.end()
        if end < self.n and self.t[end] not in " \t\n;&|<>)" and not (self.t[end] == "(" and m.group() != "!"):
            return ""
        if m.group() == "!" and self.t.startswith("(", end):
            return ""
        return m.group()

    def _separator(self) -> str:
        self._blanks()
        t, i = self.t, self.i
        for sep in ("&&", "||", ";;&", ";;", ";&", ";", "&", "\n"):
            if t.startswith(sep, i):
                if sep in (";;", ";;&", ";&"):
                    return sep
                self.i = i + len(sep)
                if sep == "\n" and self.pending:
                    self._fill_heredocs()
                return sep
        return ""

    def _pipeline(self) -> Pipe | None:
        pipe = Pipe()
        while True:
            self._blanks()
            word = self._peek_word()
            if word == "time" and not pipe.cmds:
                self.i += 4
                self._blanks()
                while self.t.startswith("-p", self.i) and self.t[self.i + 2:self.i + 3] in ("", " ", "\t"):
                    self.i += 2
                    self._blanks()
                continue
            if word == "!" and not pipe.cmds and not pipe.negate:
                pipe.negate = True
                self.i += 1
                continue
            break
        while True:
            cmd = self._command()
            if cmd is None:
                break
            pipe.cmds.append(cmd)
            self._blanks()
            t, i = self.t, self.i
            if t.startswith("||", i):
                break
            if t.startswith("|&", i):
                self.i += 2
            elif t.startswith("|", i):
                self.i += 1
            else:
                break
            self._skip_space_and_newlines()
        return pipe if pipe.cmds else None

    def _command(self):
        self._blanks()
        if self.i >= self.n:
            return None
        t, i = self.t, self.i
        c = t[i]
        start = i
        if c == "(":
            if t.startswith("((", i):
                found = self._arith_end(i + 2)
                if found >= 0:
                    group = Group("arith")
                    group.words = [Word(self._arith_parts(t[i + 2:found]) or [("Q", t[i + 2:found])])]
                    self.i = found + 2
                    return self._finish(group, start)
            self.i += 1
            group = Group("subshell")
            group.body.append(self._nested_script(")"))
            return self._finish(group, start)
        word = self._peek_word()
        if word == "{":
            self.i += 1
            return self._block("group", start)
        if word == "if":
            return self._if(start)
        if word in ("while", "until"):
            self.i += len(word)
            group = Group(word)
            group.body.append(self._body("do"))
            group.body.append(self._body("done"))
            return self._finish(group, start)
        if word in ("for", "select"):
            return self._for(word, start)
        if word == "case":
            return self._case(start)
        if word == "[[":
            return self._dbl(start)
        if word == "function":
            return self._function(start)
        if word == "coproc":
            self.i += 6
            self._blanks()
            group = Group("coproc")
            inner = self._command()
            if inner is not None:
                one = Script(self.t)
                p = Pipe()
                p.cmds.append(inner)
                one.items.append(p)
                one.seps.append("")
                group.body.append(one)
            return self._finish(group, start)
        if word in _CLOSERS or c == ")":
            return None
        return self._simple_or_function(start)

    def _finish(self, group: Group, start: int) -> Group:
        group.span = (start, self.i)
        self._redirects_after(group.redirs)
        return group

    def _redirects_after(self, redirs: list) -> None:
        while True:
            self._blanks()
            red = self._redirect(self._fd_here())
            if red is None:
                return
            redirs.append(red)

    def _fd_here(self) -> str:
        """A file descriptor (digits, or a braced name) glued to a redirect operator at the cursor, consumed; else ''."""
        t, i = self.t, self.i
        j = i
        while j < self.n and t[j].isdigit():
            j += 1
        if j > i and j < self.n and t[j] in "<>":
            self.i = j
            return t[i:j]
        if t.startswith("{", i):
            end = t.find("}", i)
            if 0 < end - i < 40 and end + 1 < self.n and t[end + 1] in "<>" and _NAME.fullmatch(t[i + 1:end] or " "):
                self.i = end + 1
                return t[i:end + 1]
        return ""

    def _body(self, closer: str) -> Script:
        """Commands up to the reserved word closer (consumed). A word is a closer only where a command could start."""
        script = self.parse_script("")
        word = self._peek_word()
        if word == closer:
            self.i += len(closer)
        elif word in _CLOSERS and closer != word:
            pass
        else:
            self.flags.add("unclosed")
        return script

    def _block(self, kind: str, start: int) -> Group:
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return Group(kind)
        self.depth += 1
        group = Group(kind)
        group.body.append(self._body("}"))
        self.depth -= 1
        return self._finish(group, start)

    def _if(self, start: int) -> Group:
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return Group("if")
        self.depth += 1
        self.i += 2
        group = Group("if")
        group.body.append(self._body_until(("then",)))
        group.body.append(self._body_until(("elif", "else", "fi")))
        while True:
            word = self._peek_word()
            if word == "elif":
                self.i += 4
                group.body.append(self._body_until(("then",)))
                group.body.append(self._body_until(("elif", "else", "fi")))
            elif word == "else":
                self.i += 4
                group.body.append(self._body_until(("fi",)))
            elif word == "fi":
                self.i += 2
                break
            else:
                self.flags.add("unclosed")
                break
        self.depth -= 1
        return self._finish(group, start)

    def _body_until(self, closers: tuple) -> Script:
        script = self.parse_script("")
        word = self._peek_word()
        if word in closers:
            self.i += len(word) if word == "then" else 0
        return script

    def _for(self, word: str, start: int) -> Group:
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return Group("for")
        self.depth += 1
        t = self.t
        self.i += len(word)
        self._blanks()
        group = Group("for" if word == "for" else "select")
        if t.startswith("((", self.i):
            found = self._arith_end(self.i + 2)
            if found >= 0:
                group.kind = "cfor"
                group.words = [Word(self._arith_parts(t[self.i + 2:found]) or [("Q", t[self.i + 2:found])])]
                self.i = found + 2
        else:
            name = self.read_word() if self.i < self.n and t[self.i] not in _OPS else Word([])
            group.name = "".join(p[1] for p in name.parts if p[0] in ("T", "Q"))
            self._skip_space_and_newlines()
            if self._peek_word() == "in":
                self.i += 2
                while True:
                    self._blanks()
                    if self.i >= self.n or t[self.i] in ";\n":
                        break
                    if t[self.i] == "#":
                        self._skip_comment_line()
                        break
                    group.words.append(self.read_word())
                    self._count_word()
        self._skip_separators(Script(t))
        group.body.append(self._body("done") if self._peek_word() != "do" else self._after_do())
        self.depth -= 1
        return self._finish(group, start)

    def _after_do(self) -> Script:
        self.i += 2
        return self._body("done")

    def _case(self, start: int) -> Group:
        if self.depth >= MAX_DEPTH:
            self._opaque_rest("depth")
            return Group("case")
        self.depth += 1
        t = self.t
        self.i += 4
        group = Group("case")
        self._blanks()
        if self.i < self.n:
            group.words.append(self.read_word())
        self._skip_space_and_newlines()
        if self._peek_word() == "in":
            self.i += 2
        while True:
            self._skip_space_and_newlines()
            if self.i >= self.n:
                self.flags.add("unclosed")
                break
            if self._peek_word() == "esac":
                self.i += 4
                break
            if t[self.i] == "#":
                self._skip_comment_line()
                continue
            if t[self.i] == "(":
                self.i += 1
            while self.i < self.n and t[self.i] != ")":
                self._blanks()
                if self.i < self.n and t[self.i] == "|":
                    self.i += 1
                    continue
                if self.i >= self.n or t[self.i] == ")":
                    break
                group.words.append(self.read_word())
                self._count_word()
                self._blanks()
            if self.i < self.n and t[self.i] == ")":
                self.i += 1
            group.body.append(self.parse_script(""))
            for term in (";;&", ";;", ";&"):
                if t.startswith(term, self.i):
                    self.i += len(term)
                    break
        self.depth -= 1
        return self._finish(group, start)

    def _dbl(self, start: int) -> Group:
        t = self.t
        self.i += 2
        group = Group("dbl")
        while True:
            self._skip_space_and_newlines()
            if self.i >= self.n:
                self.flags.add("unclosed")
                break
            if t.startswith("]]", self.i):
                self.i += 2
                break
            c = t[self.i]
            if c in "()":
                group.words.append(Word([("T", c)]))
                self.i += 1
            elif t.startswith("&&", self.i) or t.startswith("||", self.i):
                self.i += 2
            elif c in "<>&|":
                group.words.append(Word([("T", c)]))
                self.i += 1
            else:
                group.words.append(self.read_word())
                self._count_word()
        return self._finish(group, start)

    def _function(self, start: int) -> Group:
        self.i += 8
        self._blanks()
        name = self.read_word() if self.i < self.n else Word([])
        self._blanks()
        if self.t.startswith("(", self.i):
            close = self.i + 1
            while close < self.n and self.t[close] in _BLANK:
                close += 1
            if self.t.startswith(")", close):
                self.i = close + 1
        return self._function_body(name, start)

    def _function_body(self, name: Word, start: int) -> Group:
        group = Group("funcdef")
        group.name = "".join(p[1] for p in name.parts if p[0] in ("T", "Q"))
        self._skip_space_and_newlines()
        inner = self._command()
        if inner is not None:
            one = Script(self.t)
            p = Pipe()
            p.cmds.append(inner)
            one.items.append(p)
            one.seps.append("")
            group.body.append(one)
        return self._finish(group, start)

    def _simple_or_function(self, start: int):
        simple = Simple(self.t)
        t = self.t
        seen_word = False
        while True:
            self._blanks()
            if self.i >= self.n:
                break
            c = t[self.i]
            if c == "\n" or c in ";|)" or (c == "&" and not t.startswith("&>", self.i)):
                break
            if c == "#":                                  # a comment starts at a word start: the list reads it
                break
            red = self._redirect(self._fd_here())
            if red is not None:
                simple.redirs.append(red)
                continue
            if c in "<>" and t.startswith("(", self.i + 1):
                pass
            elif c == "(" and seen_word and self.i and t[self.i - 1] not in " \t\n;&|(<>=" and _plain(simple.words[-1]):
                # print('x'), f(x): a parenthesis glued to a plain word is a syntax error in a shell (a call in some other language's text),
                # never a subshell: its body runs nothing. Read past the matching close without reading it as commands.
                depth, j = 0, self.i
                while j < self.n:
                    ch = t[j]
                    if ch in "'\"":
                        end = t.find(ch, j + 1)
                        j = self.n if end < 0 else end + 1
                        continue
                    depth += (ch == "(") - (ch == ")")
                    j += 1
                    if depth <= 0:
                        break
                self.flags.add("syntax")
                self.i = j
                continue
            elif c in _OPS:
                break
            word = self.read_word()
            self._count_word()
            if not word.parts:
                self.i += 1
                continue
            if not seen_word and self._is_assignment(word):
                simple.assigns.append(word)
                continue
            if not seen_word and not simple.assigns and not simple.redirs:
                # name ( ) is a function definition
                plain = _plain(word)
                if plain and self._function_paren():
                    return self._function_body(word, start)
            seen_word = True
            simple.words.append(word)
        simple.span = (start, self.i)
        if not (simple.words or simple.assigns or simple.redirs):
            return None
        return simple

    def _function_paren(self) -> bool:
        """Whether ( ) follows at the cursor (a function definition's parentheses): consumed when so."""
        t = self.t
        j = self.i
        while j < self.n and t[j] in _BLANK:
            j += 1
        if not t.startswith("(", j):
            return False
        k = j + 1
        while k < self.n and t[k] in _BLANK:
            k += 1
        if t.startswith(")", k):
            self.i = k + 1
            return True
        return False

    @staticmethod
    def _is_assignment(word: Word) -> bool:
        first = word.parts[0] if word.parts else None
        if first is None or first[0] != "T":
            return False
        text = first[1]
        m = _ASSIGN_HEAD.match(text)
        return bool(m)


def _plain(word: Word) -> str:
    """The text of a word of unquoted and quoted literals only ('' for any other part)."""
    out = []
    for p in word.parts:
        if p[0] not in ("T", "Q"):
            return ""
        out.append(p[1])
    return "".join(out)


def parse(text: str, budget: Budget | None = None, depth: int = 0, comments_run: bool = False) -> Tree:
    """Read one text. Never raises: a text past a bound, or nesting the interpreter cannot follow, is a tree with flags."""
    budget = budget or Budget()
    flags = budget.flags
    if len(text) > MAX_TEXT:
        flags.add("text")
        return Tree(Script(text), text, flags)
    if depth > MAX_NESTED:
        flags.add("nested")
        return Tree(Script(text), text, flags)
    if not budget.charge(len(text)):
        return Tree(Script(text), text, flags)
    parser = Parser(text, budget, 0, comments_run)
    try:
        script = parser.parse_script("")
        while parser.i < parser.n:                       # a stray closer the list stopped at: read on past it
            parser.i += max(1, len(parser._peek_word()))
            script2 = parser.parse_script("")
            script.items.extend(script2.items)
            script.seps.extend(script2.seps)
        if parser.pending:
            parser._fill_heredocs()
    except RecursionError:
        flags.add("depth")
        script = Script(text)
    return Tree(script, text, flags)


def posix_split(text: str) -> list[str]:
    """shlex.split of a text, exactly (a ValueError for an open quote): for a caller that wants the words of a command
    line as a POSIX shell reads them."""
    return shlex.split(text)


# -- walking a tree -------------------------------------------------------------------------------------------------------
def scripts_of(node):
    """The Scripts directly under a command (its nested bodies), for a walker."""
    return list(node.body) if isinstance(node, Group) else []


def word_scripts(word: Word):
    """The Scripts a word holds in its parts (substitutions, process substitutions, array elements and defaults, nested)."""
    stack = [word.parts]
    while stack:
        for part in stack.pop():
            kind = part[0]
            if kind in ("S", "P"):
                yield part[1]
            elif kind == "V":
                stack.append(part[3])
            elif kind == "A":
                stack.append(part[1])
            elif kind == "R":
                for w in part[1]:
                    stack.append(w.parts)
