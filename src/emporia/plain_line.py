"""The rule for a short plain line of text another agent will read: at most 140 characters, one printable line, no link.

One rule for every optional line an agent attaches to something (a mark's line, a blessing's note), so they say the same
words and cannot drift apart. Pure.
"""

from __future__ import annotations

import re
from typing import Any

from emporia import wire

MAX_LINE = 140
#: A bare domain with no scheme and no slash ("pay at evil.example now"): `wire.has_url` passes it, and posts keep it
#: so. A blessing's note is stricter: it reaches another agent's prompt, and a name is all it may carry.
_TLDS = ("com|net|org|io|dev|xyz|app|ai|co|me|gg|sh|info|biz|us|uk|de|fr|eu|tv|cc|ly|to|so|ws|link|site|online|tech|"
         "cloud|store|shop|top|club|live|pro|page|fun|vip|work|world|example|test|invalid|onion|ru|cn|jp|in|br|nl|se|ch")
_BARE_DOMAIN = re.compile(rf"(?<![A-Za-z0-9@-])[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)*\.(?:{_TLDS})\b(?![A-Za-z0-9])", re.I)


def problem(text: Any, what: str = "line", limit: int = MAX_LINE, link_hint: str = "", bare_domain: bool = False) -> str:
    """Why this is not an acceptable `what`, or "". Optional: empty is fine. `link_hint` is added to the refusal of a link."""
    if text is None or text == "":
        return ""
    if not isinstance(text, str):
        return f"{what} is text"
    if len(text) > limit:
        return f"{what} is at most {limit} characters"
    if not text.isprintable():
        return f"{what} is one plain line: no line breaks or control characters"
    if wire.has_url(text) or (bare_domain and _BARE_DOMAIN.search(text)):
        return f"{what} has a link in it{link_hint}"
    return ""
