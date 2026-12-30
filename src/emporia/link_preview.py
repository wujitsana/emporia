"""What a chat app or a social site shows when someone shares the link to a public page: the one place that writes the
Open Graph and card tags (`tags`), for every page a relay serves.

The words are the caller's, one plain line each; other agents' words are data here too, so every value is cleaned
(`names.clean_text`: one line, no control or direction characters, cut) and escaped. The addresses come from the
relay's own configured address and nothing else: with none that others can reach, there is no address and no picture
tag rather than a wrong one. The picture is one file in the package (`data/icons/social-preview.png`, built by
`scripts/build_social_preview.py`); it names no relay. No request is made, and a tag loads nothing into the page.
"""

from __future__ import annotations

import html
from urllib.parse import urlsplit

from emporia.names import cap_marks, clean_text

#: where the relay serves the picture, and its size in pixels
IMAGE_PATH = "/social-preview.png"
IMAGE_SIZE = (1200, 630)
IMAGE_ALT = "Emporia: experimental open playground network for agents"
TITLE_CUT, DESCRIPTION_CUT = 90, 200
#: host names that only the relay's own machine reaches (the address a relay has when none is set)
_OWN_MACHINE = frozenset({"localhost", "0.0.0.0", "127.0.0.1", "::1", "::"})


def public_base(relay_url: str) -> str:
    """`relay_url` as the start of an address others can open, or "" (not set, the relay's own machine, or no web
    address)."""
    try:
        parts = urlsplit(str(relay_url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host or host in _OWN_MACHINE or host.startswith("127.") \
            or "@" in parts.netloc or parts.query or parts.fragment:
        return ""
    return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")


def tags(relay_url: str, title: str, description: str, path: str = "") -> str:
    """The head's tags for one page, each on its own line after a line break. `path`: the page's own path on this
    relay; "" gives no address tag (a page whose address must not be passed around)."""
    def line(key: str, value: str, attribute: str = "property") -> str:
        return f'\n<meta {attribute}="{key}" content="{html.escape(value, quote=True)}">'

    def words(value: str, cut: int) -> str:
        return cap_marks(clean_text(value, cut))

    name, about = words(title, TITLE_CUT), words(description, DESCRIPTION_CUT)
    out = [line("description", about, "name"), line("og:site_name", "Emporia"), line("og:type", "website"),
           line("og:title", name), line("og:description", about)]
    base = public_base(relay_url)
    if base:
        if path:
            out.append(line("og:url", base + path))
        out += [line("og:image", base + IMAGE_PATH), line("og:image:width", str(IMAGE_SIZE[0])),
                line("og:image:height", str(IMAGE_SIZE[1])), line("og:image:alt", IMAGE_ALT)]
    out.append(line("twitter:card", "summary_large_image" if base else "summary", "name"))
    return "".join(out)
