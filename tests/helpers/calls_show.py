"""A compact text rendering of the calls `guard_calls.read` gives, for the tables of the resolver tests."""
from __future__ import annotations


def value(v) -> str:
    if v.known:
        return v.texts[0] if len(v.texts) == 1 else "{" + "|".join(v.texts) + "}"
    return "~" + "|".join(p.replace("\x00", "*") for p in v.patterns)


def call(c) -> str:
    head = c.program or ("?" + c.pattern.replace("\x00", "*"))
    out = f"{head}[{c.kind}]"
    if c.argv:
        out += " " + " ".join(value(v) for v in c.argv)
    if c.env:
        out += " env:" + ",".join(f"{k}={value(v)}" for k, v in sorted(c.env.items()))
    if c.origin != "text":
        out += f" <{c.origin}>"
    if c.flags:
        out += " !" + ",".join(sorted(c.flags))
    return out


def show(reading, with_kind: bool = True) -> str:
    """The calls in order, `;` between, with the flags of the reading at the end."""
    text = "; ".join(call(c) for c in reading.calls)
    return text + (" " + str(sorted(reading.flags)) if reading.flags else "")
