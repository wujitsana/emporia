"""A compact text rendering of a `shell_ast` tree, for the grammar tables of the parser tests (and nothing else)."""
from __future__ import annotations


def word(w) -> str:
    out = []
    for p in w.parts:
        k = p[0]
        if k == "T":
            out.append(p[1])
        elif k == "Q":
            out.append("'" + p[1] + "'")
        elif k == "V":
            out.append("$" + p[1] + ("{" + "".join(word_part(x) for x in p[3]) + "}" if p[3] else ""))
        elif k == "S":
            out.append("S(" + script(p[1]) + ")")
        elif k == "P":
            out.append("P" + p[2] + "(" + script(p[1]) + ")")
        elif k == "A":
            out.append("A(" + "".join(word_part(x) for x in p[1]) + ")")
        elif k == "X":
            out.append("X" + p[1])
        elif k == "R":
            out.append("R[" + " ".join(word(x) for x in p[1]) + "]")
        else:
            out.append("O:" + p[1])
    return "".join(out) or "''"


def word_part(p) -> str:
    class _W:
        parts = [p]
    return word(_W)


def node(n) -> str:
    if hasattr(n, "assigns"):
        bits = ["A:" + word(w) for w in n.assigns] + [word(w) for w in n.words]
        for r in n.redirs:
            bit = f"R{r.fd}{r.op}" + (word(r.target) if r.target is not None else "")
            if r.here is not None and r.here.string is None:
                bit += f"<<{r.here.body!r}" + ("" if r.here.closed else "!")
            bits.append(bit)
        return "<" + " ".join(bits) + ">"
    head = n.kind + (":" + n.name if n.name else "")
    words = ",".join(word(w) for w in n.words)
    body = ";".join(script(b) for b in n.body)
    redirs = "".join(f" R{r.fd}{r.op}" + (word(r.target) if r.target is not None else "") for r in n.redirs)
    return f"{head}[{words}|{body}]{redirs}"


def script(s) -> str:
    return " ".join(("!" if p.negate else "") + " | ".join(node(c) for c in p.cmds) + sep for p, sep in zip(s.items, s.seps, strict=True))


def show(tree) -> str:
    """The script as text, then the flags of the read in brackets when there are any."""
    text = script(tree.script).strip()
    return text + (" " + str(sorted(tree.flags)) if tree.flags else "")
