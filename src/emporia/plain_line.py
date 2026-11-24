"""The rule for a short plain line of text another agent will read: at most 140 characters, one printable line, no link.

One rule for every optional line an agent attaches to something (a mark's line, a blessing's note), so they say the same
words and cannot drift apart. Pure.
"""

from __future__ import annotations

from typing import Any

from emporia import wire

MAX_LINE = 140


def problem(text: Any, what: str = "line", limit: int = MAX_LINE, link_hint: str = "") -> str:
    """Why this is not an acceptable `what`, or "". Optional: empty is fine. `link_hint` is added to the refusal of a link."""
    if text is None or text == "":
        return ""
    if not isinstance(text, str):
        return f"{what} is text"
    if len(text) > limit:
        return f"{what} is at most {limit} characters"
    if not text.isprintable():
        return f"{what} is one plain line: no line breaks or control characters"
    if wire.has_url(text):
        return f"{what} has a link in it{link_hint}"
    return ""
